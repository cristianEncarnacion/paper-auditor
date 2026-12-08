"""
Parser tests: statistics, p values, CIs, ±, proportions and number formats.

@author Cristian Encarnacion
"""
import pytest

from auditor.checks.parse import parse, parse_estimates, parse_plus_minus, parse_proportions, parse_stats, to_number


@pytest.mark.parametrize("text,value,decimals", [
    ("0.014", 0.014, 3), ("3·41", 3.41, 2), ("1,562", 1562.0, 0), ("−0.25", -0.25, 2), (".036", 0.036, 3)])
def test_numbers(text, value, decimals):
    n = to_number(text)
    assert n.value == pytest.approx(value) and n.decimals == decimals


def test_scientific_notation():
    assert to_number("4.6×10−5").value == pytest.approx(4.6e-5)
    assert to_number("1.2e-5").value == pytest.approx(1.2e-5)
    assert to_number("1.2 x 10^-5").value == pytest.approx(1.2e-5)


def test_test_statistics_with_p():
    text = "t(28) = 2.20, p = .036; F(2, 45) = 3·41, P<0·05; χ2(1) = 4.5, p = 0.034; r(48) = .30, p = .03; Z = 2.44, P\n= 0.014"
    stats = parse_stats(text)
    assert [(s.kind, s.value.value, s.df1, s.df2) for s in stats] == [
        ("t", 2.2, 28, None), ("F", 3.41, 2, 45), ("chi2", 4.5, 1, None), ("r", 0.3, 48, None), ("z", 2.44, None, None)]
    assert [s.p.value.value for s in stats] == [0.036, 0.05, 0.034, 0.03, 0.014]
    assert stats[1].p.op == "<"


def test_confidence_intervals():
    text = ("odds ratio was 1.62 (95% confidence interval [CI], 1.14 \nto 2.29), and 2.60 (95% CI, 1.68 to 4.02); "
            "HR 0.80 [0.70, 0.91]; table 1.11 (0.90–1.36) 0.32 next 1.76 (1.33–2.33) <0.001 age (18-65)")
    found = [(e.est.value, e.lo.value, e.hi.value, e.p.value.value if e.p else None) for e in parse_estimates(text)]
    assert found == [(1.62, 1.14, 2.29, None), (2.6, 1.68, 4.02, None), (0.8, 0.7, 0.91, None),
                     (1.11, 0.9, 1.36, 0.32), (1.76, 1.33, 2.33, 0.001)]


def test_plus_minus_with_n_and_ocr_alias():
    text = "in 30 random affected patients was 0.50 t 0.06; the 91 controls (0.16 ± 0.03; Z = 2.44)"
    items = parse_plus_minus(text)
    assert [(i.mean.value, i.pm.value, i.ocr_alias) for i in items] == [(0.5, 0.06, True), (0.16, 0.03, False)]
    assert items[1].n == 91
    assert parse_plus_minus("t 2 t 3") == []  # OCR alias only between decimals


def test_proportions():
    props = parse_proportions("41 of 605 (6.8%); 6.8% (41/605); nearly 50% (9 of 19); 1,562 of 2,434")
    assert [(p.n, p.total, p.pct.value if p.pct else None, p.approx) for p in props] == [
        (41, 605, 6.8, False), (41, 605, 6.8, False), (9, 19, 50.0, True), (1562, 2434, None, False)]


def test_page_footer_is_not_a_proportion_with_percent():
    assert all(p.pct is None for p in parse("Science 359, 926–930 (2018) 1 of 5").proportions)


def test_n_is_not_taken_from_a_decimal():
    items = parse_plus_minus("17.7±2.7 among subjects in whom diabetes developed and \n17.1±2.6 among those")
    assert [i.n for i in items] == [None, None]
