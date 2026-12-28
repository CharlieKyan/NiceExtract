"""Compare printed occasion labels and explicit finite member lists. Keep citations verbatim."""

import re

from .dataset_identity import literal_name


def _printed(text):
    # Recognize subscript formatting and simple typesetting commands only.
    # Do not case-fold formulae, discard signs, convert units or invent aliases.
    s = re.sub(r"\\(?:mathrm|text)\{([A-Za-z0-9-]+)\}", r"\1", text)
    s = re.sub(r"_\{(\d+)\}|<sub>(\d+)</sub>", lambda m: m[1] or m[2], s)
    return re.sub(r"(?<=[a-zA-Z])\$\s*-(?=[a-zA-Z])", "-", s)


def occasion_named(label, text):
    if not label:
        return False
    if re.search(literal_name(label) + r"(?![+-])", text):
        return True
    if re.fullmatch(r"[a-z]{5,}", label) and text.lstrip().startswith(label.capitalize()):
        return bool(re.match(literal_name(label.capitalize()), text.lstrip()))
    return bool(re.search(literal_name(_printed(label)) + r"(?![+-])", _printed(text)))


# These are scope boundaries and counterevidence. The proposed relationship
# still has to come from the reader, with a verbatim claim for both endpoints.
_CLAIM = re.compile(r"(?<!\bFig)\.\s+|[;；。!！\n]|\b(?:whereas|while|but(?!\s+not))\b|但|而(?!非)", re.I)
_EXCLUSION = re.compile(r"\b(?:rather than|instead of|but not|excluding|except(?: for)?|other than)\b"
                        r"|而非|并非|不包括|除去", re.I)
_NEGATED = re.compile(r"\b(?:no|not|never|neither|without|failed to|outside|absent|excluded|omitted|withdrew|"
                      r"reject(?:s|ed)?|disqualified|denied)\b|未|没有|缺席|排除|除外|并不|不属于|不在|拒绝", re.I)
_TENTATIVE = re.compile(r"\b(?:if|unless|may|might|would|could|planned|proposed|considered|"
                        r"mentioned|referenced|discussed|candidates?)\b|[?？]|可能|计划|仅提及|讨论|考虑", re.I)
_INDIRECT = re.compile(r"\b(?:before|after|compared|prepared)\b|之前|之后|相比", re.I)
_COORDINATION = re.compile(r"[,，](?!\d)(?:\s+and\b)?|\band\b|以及", re.I)
_PREDICATE = re.compile(r"\b(?:[a-z]+ed|was|were|is|are|had|has|[a-z]{2,}\s+[a-z]{2,}\s+(?:in|under|during|within))\b"
                        r"|[\u3400-\u9fff]{2,}")


def tentative_claim(text):
    """A proposal or discussion alone cannot establish a realized setting or participant."""
    return bool(_TENTATIVE.search(text))


def assertion_boundaries(part):
    """Find independent predicates. Keep a coordinated list under its shared qualifier."""
    start = 0
    separators = list(_COORDINATION.finditer(part))
    for i, separator in enumerate(separators):
        stop = separators[i + 1].start() if i + 1 < len(separators) else len(part)
        if (_PREDICATE.search(part, start, separator.start())
                and _PREDICATE.search(part, separator.end(), stop)):
            yield separator
            start = separator.end()


def _claims(quote):
    """Split coordinated clauses only when each makes its own assertion."""
    for part in _CLAIM.split(quote):
        start = 0
        for separator in assertion_boundaries(part):
            yield part[start:separator.start()]
            start = separator.end()
        yield part[start:]


def same_assertion(name, label, quote):
    """A model may explain unfamiliar wording, but not join separate assertions."""
    return any(occasion_named(name, part) and occasion_named(label, part)
               and not tentative_claim(part) for part in _claims(quote))


def shared_identifier(scope, member):
    """Find a single printed identifier in common for a second opinion.

    Compare only literal identifiers including letters and digits; allow
    typographical variants of subscripts. Never modify either excerpt.
    """
    tokens = re.findall(
        r"(?<![\w.+/-])[A-Za-z](?:[A-Za-z0-9-]|\\(?:mathrm|text)\{[A-Za-z0-9-]+\})*"
        r"(?:_\{\d+\}|<sub>\d+</sub>|\d+)(?![\w.+/-])", member)
    shared = {token for token in tokens if occasion_named(token, scope)}
    if len(shared) == 1:
        return shared.pop()


def _compound(name, part, quote):
    """A printed slash label can corroborate an inverted, coordinated list."""
    if name.count("/") != 1 or not re.search(literal_name(name), quote):
        return False
    common, member = name.split("/")
    if not common or not member:
        return False
    return bool(re.search(literal_name(member) + r"(?:\s*,\s*(?:and\s+)?[\w-]+){0,12}"
                          r"\s+supported\s+" + literal_name(common), part))


def _assertion(owner, occasion, part):
    """Only explicit participation or observation licenses an unreviewed projection.

    A past-tense verb alone establishes neither participation nor polarity.
    """
    listed = r"(?:\s*(?:,\s*(?:and\s+)?|and\s+|、|和|及)(?:(?![和及])[\w./+-])+)*"
    observation = r"(?:were|was|is|are)\s+(?:both\s+|all\s+)?(?:tested|measured|evaluated)"
    if owner.end() <= occasion.start():
        bridge = part[owner.end():occasion.start()]
        return bool(re.fullmatch(listed + r"\s*(?:(?:participate[ds]?|(?:takes?|took)\s+part|" + observation
                                 + r")\s+(?:in|under|during|within)|(?:参加|参与)了?)\s*", bridge, re.I))
    if occasion.end() > owner.start():
        return False
    bridge = part[occasion.end():owner.start()]
    # Occasion as subject, or as a modifier preceding the list of members.
    if (re.match(r"\s+(?:involve[ds]?|include[ds]?)\b|(?:包括|包含)(?:了)?", bridge, re.I)
            and not re.search(r"\b(?:of|for|in|on|about|from|to|by)\b", bridge, re.I)):
        return True
    return bool(re.match(listed + r"\s*(?:" + observation + r"\b|(?:接受|进行)了?(?:测试|测量))",
                         part[owner.end():], re.I))


def membership_status(name: str, label: str, quote: str) -> str:
    """Check the local scope of an already proposed membership, never infer a roster.

    No search outside the cited text. A bare list or separate mentions are
    insufficient. An explicit contrary assignment takes priority, even if a
    different sentence in the same quote could support the proposed pairing.
    """
    if not name or not label or not quote:
        return "unresolved"
    result = "unresolved"
    name, label, quote = map(_printed, (name, label, quote))
    subject = re.compile(literal_name(name) + r"(?![+-])")
    occasion = re.compile(literal_name(label) + r"(?![+-])")
    for part in _claims(quote):
        event = occasion.search(part)
        if not event:
            continue
        owner = subject.search(part)
        if not owner and not _compound(name, part, quote):
            continue
        exception = _EXCLUSION.search(part)
        if exception:
            before = part[:exception.start()]
            if not occasion_named(label, before) or not subject.search(before):
                return "opposed"
            part = before
        if _NEGATED.search(part):
            return "opposed"
        if tentative_claim(part) or _INDIRECT.search(part):
            continue
        if not owner or _assertion(owner, event, part):
            result = "supported"
    return result


# Only a printed template plus an explicit finite list, such as
# "(F-xh, x = 2, 4, and 8)". A range never implies any intermediate member.
_SERIES = re.compile(
    r"\((?P<template>[A-Za-z0-9_./+-]{1,80})\s*,\s*\$?(?P<symbol>[a-zA-Z])\s*=\s*"
    r"(?P<values>\d+\$?(?:\s*,\s*(?:and\s+)?\d+){1,60})\s*\)")


def series(text):
    found = []
    for match in _SERIES.finditer(text):
        template, symbol = match["template"], match["symbol"]
        numbers = re.findall(r"\d+", match["values"])
        if template.count(symbol) != 1 or len(set(numbers)) != len(numbers):
            continue
        members = [template.replace(symbol, value) for value in numbers]
        found.append((match, members))
    return found


def members_in(text, candidates):
    names = {n for n in candidates if n and re.search(literal_name(n), text)}
    groups = series(text)
    if (len(groups) == 1 and re.search(r"\b(?:all|each|both|every)\b|全部|均", text, re.I)
            and not re.search(r"\b(?:only|except|excluding|other than)\b|仅|除外|不含", text, re.I)):
        names.update(set(groups[0][1]).intersection(candidates))
    return names


def without_enumeration(text):
    """List punctuation separates member names, not the value from its qualifier."""
    found = series(text)
    if len(found) != 1:
        return text
    match, _ = found[0]
    return text[:match.start()] + " " + text[match.end():]
