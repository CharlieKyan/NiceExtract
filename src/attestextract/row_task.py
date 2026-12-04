"""Resolve the public row contract before reading a document or using a backend."""

import re

from .errors import ConfigurationError

_CONDITION_ROWS = "The reported object, separating experiments and measurement conditions."

def _identity_stem(field):
    # Use identifier conventions only. A domain-specific noun alone is not
    # evidence that the user wants it to identify a row.
    leaf = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", field.rsplit(".", 1)[-1])
    leaf = re.sub(r"[_\-\s]+", " ", leaf).strip().casefold()
    match = re.fullmatch(r"(?:(.*?) )?(name|label|identifier|id|subject|object)", leaf)
    if match:
        return match.group(1) or ""
    match = re.fullmatch(r"(.*?)(名称|名字|标识符|标识|编号|主体|对象)", leaf)
    return match.group(1) if match else None


def _infer_subject(fields, definition):
    if definition:
        # An explicit "one row per <column>" also works for bare nouns such as "machine".
        matches = []
        for key in fields:
            leaf = re.escape(key.rsplit(".", 1)[-1])
            if re.search(rf"(?:\bper\s+(?:reported\s+)?{leaf}\b|按\s*{leaf}\s*(?:分行|记录|归档)|"
                         rf"每(?:行(?:代表|记录)?(?:一个|一台|一种|一个具体的)?|个|台|种){leaf}(?:一行|的|[，。\s]|$))",
                         definition, re.IGNORECASE):
                matches.append(key)
        if len(matches) == 1:
            return matches[0]
    candidates = {key: stem for key in fields if (stem := _identity_stem(key)) is not None}
    if len(candidates) == 1:
        key, stem = next(iter(candidates.items()))
        if definition and stem:
            # A differently named identifier can describe a test or component of
            # the requested subject. Ask when the user explicitly names that subject.
            target = re.search(r"\b(?:one |each )?row per (?:reported )?([\w-]+)|"
                               r"按\s*([^\s，。、]+?)\s*(?:记录|分行|归档)|"
                               r"每(?:台|个|种)([^\s，。、]+?)一行", definition, re.IGNORECASE)
            if target:
                name = next(group for group in target.groups() if group)
                if name.casefold().rstrip("s") != stem.rstrip("s"):
                    raise ConfigurationError("Add a subject column for " + name
                                             + " or explicitly mark the intended column with role=subject.")
        return key
    if definition and candidates:
        mentioned = []
        for key, stem in candidates.items():
            if not stem:
                continue
            pattern = re.escape(stem)
            if stem.isascii():
                pattern = rf"\b{pattern}s?\b"
            if re.search(pattern, definition, re.IGNORECASE):
                mentioned.append(key)
        if len(mentioned) == 1:
            return mentioned[0]
    if candidates:
        raise ConfigurationError("Which column identifies one row? Set subject_label_field or mark "
                                 "role=subject on one of: " + ", ".join(candidates))
    raise ConfigurationError("Which column identifies one row? Add a subject column to the field list "
                             "or mark an existing column with role=subject (subject_label_field).")


def resolve_row_options(task, options, *, table_subject=None):
    """Explicit legacy inputs keep their historical layout; new column-first tasks get research rows."""
    materials = task.input_materials
    if materials is None:
        return options
    if options is not None and not isinstance(options, dict):
        raise ConfigurationError("dataset_options must be an object.")
    opts = dict(options or {})
    roles = {name: spec.role for name, spec in materials.field_types.items() if spec.role}
    if not (materials.compiler_revision == "formal-rows-v1" or roles or opts.get("row_policy") in ("formal", "research")):
        return options
    if opts.get("row_policy") == "legacy":
        return options
    if opts.get("row_policy") not in (None, "formal", "research"):
        raise ConfigurationError("row_policy must be legacy, formal or research.")
    declared = [name for name, role in roles.items() if role == "subject"]
    subject = opts.get("subject_label_field")
    if len(declared) > 1 or declared and subject and subject != declared[0]:
        raise ConfigurationError("Declare one consistent subject column in the task and dataset options.")
    definitions = [v for v in (table_subject, materials.row_definition, opts.get("row_subject")) if v is not None]
    if any(not isinstance(v, str) or not v.strip() for v in definitions):
        raise ConfigurationError("row_definition must describe one row.")
    if len(set(definitions)) > 1:
        raise ConfigurationError("Use the same row_definition, table_subject and dataset row_subject.")
    definition = materials.row_definition or opts.get("row_subject") or table_subject
    context = opts.get("context_fields", ())
    if not isinstance(context, (tuple, list)) or any(not isinstance(f, str) for f in context):
        raise ConfigurationError("context_fields must be an array of column names.")
    if len(set(context)) != len(context) or any(roles.get(key) in ("attribute", "subject") for key in context):
        raise ConfigurationError("Context columns must be distinct and cannot also be result or subject columns.")
    context = list(dict.fromkeys([*context, *(key for key, role in roles.items() if role == "context")]))
    fields = materials.field_list
    candidates = [key for key in fields if key not in context and roles.get(key) != "attribute"]
    use_source_owner = (opts.get("row_policy", "research") == "research" and definition in (None, _CONDITION_ROWS) and not declared
                        and subject is None and not any(_identity_stem(key) is not None for key in candidates))
    if subject is None and not use_source_owner:
        subject = declared[0] if declared else _infer_subject(candidates, definition)
    if subject is not None and (not isinstance(subject, str) or subject not in fields or
                                subject in context or roles.get(subject) == "attribute"):
        raise ConfigurationError("The subject column must be a declared column separate from attributes and context.")
    identity_fields = opts.get("identity_fields", ())
    if not isinstance(identity_fields, (list, tuple)):
        raise ConfigurationError("identity_fields must be an array of column names.")
    if not any(key != subject and key not in context and key not in identity_fields for key in fields):
        raise ConfigurationError("Include at least one requested attribute besides identity and context.")
    row_subject = definition or (_CONDITION_ROWS
                                 if use_source_owner else f"One row for a reported {subject}, separating distinct measurement scopes.")
    opts.update(row_policy=opts.get("row_policy", "research"), subject_label_field=subject, context_fields=context,
                row_subject=row_subject)
    return opts


def describe_rows(task, *, dataset_options=None):
    """Return the formal contract for one task without opening a document or a model."""
    from .dataset_io import check_dataset_request
    from .task_input import resolve_task

    compiled = resolve_task(task)
    if dataset_options is not None and not isinstance(dataset_options, dict):
        raise ConfigurationError("dataset_options must be an object.")
    options = dict(dataset_options or {})
    options.setdefault("row_policy", "research")
    resolved = resolve_row_options(compiled, options)
    check_dataset_request(compiled, resolved)
    return resolved
