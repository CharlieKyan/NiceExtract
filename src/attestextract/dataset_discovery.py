"""Verify the explicit local property/value expression of a new source finding."""

import re

from .dataset_citation import _EXTRA_UNIT
from .measurement_syntax import _NUMBER


_LIMIT = (r"(?:(?:<|>|≤|≥|≲|≳|~|≈|<=|>=|约为?|大约|小于|大于|低于|高于|至少|至多|不超过|不少于|"
          r"below|above|under|over|about|approximately|less than|greater than|more than|"
          r"at least|at most|up to|no more than|no less than)\s*)?")
_INTERVAL = r"(?:–|—|-|~|～|至|到|to|±)"
_NUMERAL = rf"(?:[+−-]?\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|{_NUMBER})"
_QUANTITY = re.compile(rf"{_LIMIT}{_NUMERAL}(?:\s*{_INTERVAL}\s*{_NUMERAL})?", re.I)
_LINK = re.compile(r"\s*(?:(?:=|:|：|为|是|达|达到|测得|分别为|"
                   r"(?:was|is|were|are|of|reached|measured|averaged|totalled|equalled|"
                   r"recorded)\b)\s*)*", re.I)
_FOLLOW = re.compile(r"^\s*(?:$|[.,;:，。；:、)）]|"
                     r"(?:at|under|for|in|during|when|with|on|after|before|and|while|was|were)\b|"
                     r"时|条件下|左右|，|。)", re.I)

_BREAK = re.compile(r"(?<!\d),|,(?!\d{3}\b)|[，;；。!?！？\n]|"
                    r"\b(?:while|whereas|but|and(?!\s+[+−-]?\d))\b|而|且", re.I)


def finding_clauses(source):
    return [part.strip() for part in _BREAK.split(source)]


def quantity_fits(finding, clause):
    """A quantity needs its whole reported expression and its own property, in the same arm."""
    if not _QUANTITY.fullmatch(finding.value):
        return False
    for match in re.finditer(re.escape(finding.value), clause):
        prefix = clause[:match.start()]
        _, prop, link = prefix.rpartition(finding.source_property)
        if not prop or not _LINK.fullmatch(link.replace(finding.entity, "", 1)):
            continue
        tail = clause[match.end():]
        if finding.unit:
            # The submitted spelling must match, including any denominator or exponent.
            unit = re.match(r"\s*" + re.escape(finding.unit) + _EXTRA_UNIT, tail)
            if not unit:
                continue
            tail = tail[unit.end():]
        elif re.match(rf"\s+(?:and|or)\s+{_NUMBER}", tail, re.I):
            continue  # The list may share its final unit.
        if not _FOLLOW.match(tail) or re.match(rf"\s*(?:[.,]\d|{_INTERVAL}\s*{_NUMBER})", tail, re.I):
            continue
        return True
    return False
