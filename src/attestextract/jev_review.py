"""Review frozen observations with a local decision model and export a separate dataset."""

from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .dataset import _confirmed_corroborations
from .dataset_io import _read_json_object, save_dataset
from .execution import digest
from .jev_backend import validate_choice
from .jev_field import field_request
from .jev_packets import make_packets, needs_review
from .jev_projection import final_dataset


_APP_ID = 0x41584A56
_PROTOCOL = "jev-dataset-v1"


def _initialize(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        app = db.execute("PRAGMA application_id").fetchone()[0]
        if app == 0 and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
            db.execute(f"PRAGMA application_id={_APP_ID}")
            db.execute("CREATE TABLE answers (job TEXT PRIMARY KEY, response TEXT NOT NULL, checksum TEXT NOT NULL)")
        elif app != _APP_ID:
            raise ValueError("Use a dedicated Jev review ledger.")


def _predict(db, job, engine, request):
    # Local inference has no remote side effect. A crash rolls back this one
    # decision. Concurrent runs using the same ledger reuse the committed answer.
    criteria = request["questions"]["disposition"]["criteria"]
    with db:
        db.execute("BEGIN IMMEDIATE")
        entry = db.execute("SELECT response, checksum FROM answers WHERE job=?", (job,)).fetchone()
        if entry is None:
            answer = engine.predict(request)
        else:
            answer = json.loads(entry[0])
            if digest([job, answer]) != entry[1]:
                raise ValueError("Invalid Jev ledger receipt checksum.")
        choice, confidence = validate_choice(answer, criteria)
        if entry is None:
            db.execute("INSERT INTO answers VALUES (?,?,?)",
                       (job, json.dumps(answer, ensure_ascii=False, allow_nan=False), digest([job, answer])))
    return {"choice": choice, "confidence": confidence, "response": answer, "job_id": job}, entry is not None


def _research_challenges(dataset, decisions):
    """A choice triggers another source check only when it disputes a displayed assignment."""
    by_id = {o["observation_id"]: o for o in dataset["observations"]}
    challenges, supporting = [], {}
    for vote in decisions:
        obs = by_id[vote["observation_id"]]
        if not obs["row_ids"] or obs.get("research_status") == "note_only":
            continue
        subject = obs.get("research_subject") or obs.get("formal_subject") or {}
        direct = vote["axis"] == "direct_owner"
        if not direct and vote["axis"] != "row_subject":
            continue
        label = subject.get("direct_label" if direct else "label")
        key = subject.get("direct_id" if direct else "id")
        # Naming a parent already available through a documented association
        # agrees with that lookup. It adds no evidence for moving the cell.
        if (not direct and vote["choice"] == "bind" and subject.get("associated_parent_id")
                and vote.get("target_id") == subject["associated_parent_id"]):
            continue
        if vote["choice"] == "outside" or (vote["choice"] == "bind" and
                (vote.get("label") != label or key and vote.get("target_id") != key)):
            challenges.append(vote)
        elif direct and vote["choice"] == "bind":
            supporting[vote["job_id"]] = vote
    dependencies = {vote.get("requires_direct_job_id") for vote in challenges}
    return [v for k, v in supporting.items() if k in dependencies] + challenges


def _note_field_objections(dataset, report):
    """Keep the local model's field objection beside the disputed reading and its source."""
    objections = {item["observation_id"]: item["selected"] for item in report["items"]
                  if item["axis"] == "field_fit" and (item.get("selected") or {}).get("choice") == "exclude"}
    observations = {o["observation_id"]: o for o in dataset["observations"]}
    for proof in dataset["lineage"]["rows"]:
        for oid in proof["observations"]:
            if oid not in objections:
                continue
            obs = observations[oid]
            if oid not in proof["cells"].get(obs["field"], ()):
                continue
            note = {k: obs.get(k) for k in ("observation_id", "field", "value", "unit", "source_property", "conditions")}
            note.update(reason="field_objection", text="JEV 对此读数的字段或用途有异议，请核对引文",
                        evidence=objections[oid]["evidence"])
            proof.setdefault("research_notes", []).append(note)


def review_dataset(source_path, dataset_path, output_dir, engine, *, ledger_path=None, progress=None, trial_axes=()):
    """Run the complete pending observation queue. Reuse scored packets on restart."""
    source_path, dataset_path = Path(source_path).resolve(), Path(dataset_path).resolve()
    if dataset_path.is_dir():
        dataset_path = dataset_path / "dataset.json"
    target = Path(output_dir).resolve()
    ledger = Path(ledger_path).resolve() if ledger_path else target.with_name(target.name + ".sqlite")
    if target.exists() or target == ledger:
        raise ValueError(f"Choose a new Jev dataset output directory: {target}")
    if (ledger.suffix.lower() != ".sqlite" or ledger in (source_path, dataset_path)
            or target in ledger.parents
            or dataset_path.name == "dataset.json" and any(
                dataset_path.parent in p.parents for p in (ledger, target))):
        raise ValueError("Keep the new output and its .sqlite ledger outside the frozen dataset directory.")
    data = _read_json_object(dataset_path)
    source = source_path.read_bytes().decode("utf-8")
    if data.get("dataset_version") != "2" or data.get("source_sha256") != sha256(source.encode()).hexdigest():
        raise ValueError("Expected a version 2 dataset and its byte-identical UTF-8 source.")
    if "jev_review" in data:
        raise ValueError("Use the original dataset for Jev review or resume.")
    if "formal_projection" in data:
        from .dataset import project_rows
        from .jev_evidence_review import review_evidence_rows
        policy = data["formal_projection"]
        if policy.get("protocol") != "formal-v1":
            raise ValueError("Unsupported formal projection version.")
        options = {"subject_label_field": policy["subject_label_field"], "context_fields": policy["context_fields"]}
        row_policy = policy.get("row_policy", "formal")
        data = project_rows(data, source, row_policy=row_policy, **options, decisions=policy["decisions"])
        axes = {"direct_owner", "row_subject", *trial_axes}
        if row_policy == "research":
            axes.add("field_fit")
        report = review_evidence_rows(data, source, **options, engine=engine, ledger_path=ledger,
                                      enabled_axes=trial_axes, axes=axes,
                                      progress=progress)
        applicable = report["decisions"]
        if row_policy == "research":
            applicable = _research_challenges(data, applicable)
            report["ownership_policy"] = "recheck_disputed_displayed_assignments"
            report["applied_review_jobs"] = [v["job_id"] for v in applicable]
        if applicable:
            decisions = {(d["observation_id"], d["axis"], d.get("other_observation_id")): d
                         for d in [*policy["decisions"], *applicable]}
            final = project_rows(data, source, row_policy=row_policy, **options, decisions=list(decisions.values()))
        else:
            final = data
        if row_policy == "research":
            _note_field_objections(final, report)
        report.update(baseline_rows=len(data["rows"]), final_rows=len(final["rows"]))
        final["jev_review"] = report
        destination = target.with_name(target.name + ".partial-" + uuid4().hex[:8]) if report["errors"] else target
        save_dataset(final, destination, document=source_path.name)
        return destination, report
    if trial_axes:
        raise ValueError("Trial evidence axes require a formal projection.")
    baseline_digest = digest(data)
    baseline_rows = len(data["rows"])
    layout = data.get("subject_organization")
    if layout:
        from .dataset_organization import unorganized_dataset
        data = unorganized_dataset(data)
    packets = list(make_packets(data, source))
    published = _confirmed_corroborations(data["observations"])
    expected = [o["observation_id"] for o in data["observations"] if needs_review(data, o, published)]
    ids = [p["observation_id"] for p in packets]
    if len(set(ids)) != len(ids) or sorted(ids) != sorted(expected):
        raise ValueError("Jev queue does not account for every pending observation exactly once.")
    decisions, failures, first_pass, field_checks, reused = {}, {}, {}, {}, 0
    ledger.parent.mkdir(parents=True, exist_ok=True)
    model_identity = engine.identity if packets else None
    with closing(sqlite3.connect(ledger, timeout=180)) as db:
        _initialize(db)
        for i, packet in enumerate(packets, 1):
            oid = packet["observation_id"]
            # Option order affects the tokens used by a choice model.
            encoded = json.dumps(packet["request"], ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            job = digest([_PROTOCOL, model_identity, data["source_sha256"], oid, encoded, packet["options"]])
            try:
                decision, cached = _predict(db, job, engine, packet["request"])
                if packet.get("review_axis") == "field_type":
                    field_checks[oid] = {"request": packet["request"], "decision": decision}
                else:
                    first_pass[oid] = decision
                if decision["choice"] in packet["options"] and packet["options"][decision["choice"]].get("role") != "filing_subject":
                    # Judge the literal value against the field independently of the selected owner.
                    question = field_request(packet)
                    field_job = digest([job, "field-check", json.dumps(question, ensure_ascii=False)])
                    checked, from_cache = _predict(db, field_job, engine, question)
                    field_checks[oid] = {"request": question, "decision": checked}
                    cached = cached and from_cache
                    if checked["choice"] != "supported":
                        decision = {**checked, "choice": "review", "basis": "field_check",
                                    "field_verdict": checked["choice"]}
            except ValueError as exc:
                failures[oid] = str(exc)
                state = "error"
            else:
                decisions[oid] = decision
                reused += int(cached)
                state = "cached" if cached else decision["choice"]
            if progress:
                progress(i, len(packets), state)
    final = final_dataset(data, packets, decisions)
    for obs in final["observations"]:
        check = field_checks.get(obs["observation_id"])
        if check:
            obs["jev_review"]["field_verdict"] = check["decision"]["choice"]
            obs["jev_review"]["field_job_id"] = check["decision"]["job_id"]
    if layout:
        from .dataset_organization import organize_dataset
        # A content review can already have removed a formerly displayed observation.
        visible = {o["observation_id"] for o in final["observations"] if o.get("row_ids")}
        decisions_to_apply = []
        for decision in layout["decisions"]:
            ids = [oid for oid in decision["observation_ids"] if oid in visible]
            if ids:
                retained = {**decision, "observation_ids": ids}
                if "fixed_observation_ids" in retained:
                    retained["fixed_observation_ids"] = [oid for oid in retained["fixed_observation_ids"] if oid in visible]
                decisions_to_apply.append(retained)
        final = organize_dataset(final, source, decisions=decisions_to_apply, fixed_fields=layout["fixed_fields"])
    counts = Counter(obs["delivery"] for obs in final["observations"])
    outcomes = Counter(obs["jev_review"]["state"] for obs in final["observations"] if "jev_review" in obs)
    records = []
    for packet in packets:
        oid = packet["observation_id"]
        records.append({**packet, "subject_check": first_pass.get(oid), "field_check": field_checks.get(oid),
                        "decision": decisions.get(oid), "error": failures.get(oid)})
    final["jev_review"] = {"protocol": _PROTOCOL, "model": "Intern-Decision-4B", "model_identity": model_identity,
                           "baseline_digest": baseline_digest, "queued": len(packets), "scored": len(decisions),
                           "cached": reused, "errors": len(failures), "observations_by_delivery": dict(counts),
                           "outcomes": dict(outcomes), "baseline_rows": baseline_rows, "final_rows": len(final["rows"]),
                           "subject_checks": len(first_pass), "field_checks": len(field_checks),
                           "items": records}
    destination = target.with_name(target.name + ".partial-" + uuid4().hex[:8]) if failures else target
    save_dataset(final, destination, document=source_path.name)
    return destination, final["jev_review"]
