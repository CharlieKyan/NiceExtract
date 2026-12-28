"""Synthetic source-selection examples. No option by itself proves a relationship."""

import pytest

from niceextract.evidence_options import quote_options, value_options


def passage(raw, **extra):
    return dict(quote=raw, start=7, end=7 + len(raw), **extra)


def excerpts(options, raw, **extra):
    source = "prefix " + raw + " trailing"
    return [source[a:b] for a, b in options(passage(raw, **extra))]


def test_original_formula_includes_unmodified_sign_exponent_and_unit():
    formula = r"$−1 . 7 \times 1 0 ^ { - 4 } ~ \mu \mathrm { s }$"
    raw = "🌐 初始为" + formula + "，基准为 0.2。"
    assert excerpts(value_options, raw) == [formula]
    assert excerpts(quote_options, raw) == [
        "🌐 初始为" + formula + "，", raw, "基准为 0.2。"]


def test_delimited_math_protects_punctuation_and_preserves_embedded_line_breaks():
    raw = "\\(v_{1, 2}\\) matched \\[q; r\\]. Then $$\r\nx, y\r\n$$."
    assert excerpts(value_options, raw) == [r"\(v_{1, 2}\)", r"\[q; r\]", "$$\r\nx, y\r\n$$"]
    assert excerpts(quote_options, raw) == [
        r"\(v_{1, 2}\) matched \[q; r\].", "Then $$\r\nx, y\r\n$$."]


def test_repeated_passages_keep_distinct_absolute_positions():
    ref = passage("A $2$. A $2$.")
    assert value_options(ref) == [(9, 12), (16, 19)]
    assert quote_options(ref) == [(7, 13), (14, 20)]


def test_plain_prose_and_escaped_dollars_are_not_formula_values():
    assert not value_options(passage(r"From \$2 to \$3 for 1.75 g."))
    assert excerpts(value_options, r"\$4, plus $\{u, v\}$") == [r"$\{u, v\}$"]
    assert not value_options(passage(r"\mathrm{v} rose 1.2 units"))


@pytest.mark.parametrize("raw", [
    "$u", "$$", "$ $$", r"\(x\]", r"\[x", r"$x^{2$", r"$x}{z$", r"$x\$", "\\)",
])
def test_ambiguous_math_boundaries_offer_no_replacement(raw):
    assert not value_options(passage(raw))
    assert not quote_options(passage(raw))


def test_only_a_whole_short_cell_can_be_a_plain_value():
    assert excerpts(value_options, "  0.05 ± 0.02  ", column=0) == ["0.05 ± 0.02"]
    assert not value_options(passage("0.05 ± 0.02", table="caption"))
    assert excerpts(value_options, " $a$ ", column=1) == ["$a$"]
    assert not value_options(passage("$a$ extra", column=1))
    assert not value_options(passage("$a$; $b$", column=0))
    assert not value_options(passage("abc" * 100, column=0))


def test_adjacent_clauses_keep_their_spacing_without_combining_sentences():
    text = "A reported 3.14,  B reported 7.1. 「丙重复了。」丁未报告。"
    assert excerpts(quote_options, text) == [
        "A reported 3.14,", "A reported 3.14,  B reported 7.1.", "B reported 7.1.",
        "「丙重复了。」", "丁未报告。"]


def test_three_clauses_retain_the_sentence_and_both_adjacent_pairs():
    text = "甲组，第二轮，1.3。乙组未测。"
    assert excerpts(quote_options, text) == [
        "甲组，", "甲组，第二轮，", "甲组，第二轮，1.3。", "第二轮，", "第二轮，1.3。", "1.3。", "乙组未测。"]


def test_do_not_clip_an_oversize_expression_or_accept_an_impossible_reference():
    raw = "$" + "x" * 600 + "$"
    assert not value_options(passage(raw))
    assert not quote_options(passage(raw))
    bad = dict(quote="$x$", start=7, end=9)
    assert not value_options(bad)
    assert not quote_options(bad)
