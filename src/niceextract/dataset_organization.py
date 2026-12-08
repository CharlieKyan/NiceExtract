"""Organize one frozen document while retaining the projection needed for a later review."""

from copy import deepcopy

from .dataset_annotations import finalize_annotations
from .dataset_statistics import set_statistic_columns
from .dataset_subject_identity import subject_identities
from .dataset_subject_rows import organize_subject_rows


_OBSERVATION_KEYS = ("row_ids", "delivery", "corroborates", "corroborating_observations")
_COMPUTED_CELLS = {"statistics", "cell_annotations", "subject_annotations"}


def unorganized_dataset(dataset):
    """Recover the pre-organization evidence view for independent adjudication."""
    if "formal_projection" in dataset:
        from .dataset_formal import pre_formal_dataset
        result = pre_formal_dataset(dataset)
        if "subject_organization" not in result:
            return result
    else:
        result = deepcopy(dataset)
    ledger = result.pop("subject_organization")
    prior = ledger["prior_projection"]
    result["rows"] = prior["rows"]
    result["lineage"]["rows"] = prior["lineage_rows"]
    for obs in result["observations"]:
        old = prior["observation_changes"].get(obs["observation_id"])
        if old is not None:
            for key in _OBSERVATION_KEYS:
                obs.pop(key, None)
            obs.update(old)
    set_statistic_columns(result)
    if prior["annotated"]:
        finalize_annotations(result)
    else:
        result.pop("annotation_columns", None)
    return result


def organize_dataset(dataset, source, *, decisions=None, fixed_fields=None):
    """Return a separate, schema-only subject view of a single source-linked dataset."""
    if "formal_projection" in dataset:
        from .dataset import project_rows
        from .dataset_formal import pre_formal_dataset
        contract = dataset["formal_projection"]
        organized = organize_dataset(pre_formal_dataset(dataset), source, decisions=decisions, fixed_fields=fixed_fields)
        return project_rows(organized, source, row_policy=contract.get("row_policy", "formal"),
                            subject_label_field=contract["subject_label_field"],
                            context_fields=contract["context_fields"], decisions=contract["decisions"])
    previous = dataset.get("subject_organization", {})
    if decisions is None:
        decisions = previous.get("decisions", [])
    if fixed_fields is None:
        fixed_fields = previous.get("fixed_fields", [])
    if not isinstance(decisions, (tuple, list)):
        raise ValueError("Subject decisions must be a list of evidence-backed decisions.")
    if (not isinstance(fixed_fields, (tuple, list)) or any(f not in dataset["schema"] for f in fixed_fields)
            or len(set(fixed_fields)) != len(fixed_fields)):
        raise ValueError("Fixed fields must be distinct task field names.")
    original = unorganized_dataset(dataset) if previous else dataset
    result = deepcopy(original)
    identities = subject_identities(result, source, decisions=decisions)
    organize_subject_rows(result, identities, fixed_fields=fixed_fields, source=source)
    prior_obs = {}
    for before, after in zip(original["observations"], result["observations"], strict=True):
        if any(before.get(k) != after.get(k) for k in _OBSERVATION_KEYS):
            prior_obs[before["observation_id"]] = {k: deepcopy(before[k]) for k in _OBSERVATION_KEYS if k in before}
    result["subject_organization"].update(
        protocol="concrete-v1", decisions=deepcopy(list(decisions)),
        prior_projection={"rows": deepcopy(original["rows"]), "observation_changes": prior_obs,
                          "annotated": "annotation_columns" in original,
                          "lineage_rows": [{k: deepcopy(v) for k, v in proof.items() if k not in _COMPUTED_CELLS}
                                           for proof in original["lineage"]["rows"]]},
    )
    return result
