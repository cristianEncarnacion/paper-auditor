"""
Tests for the GRIM / GRIMMER check.

@author Cristian Encarnacion
"""
from auditor.checks import grim
from auditor.checks.parse import to_number
from auditor.models import Verdict
from tests.checks.conftest import store_of, text_span


def _run(text):
    return grim.check(store_of(text_span(text)), [])


def test_grim_math():
    assert not grim.grim_consistent(to_number("5.19"), 28)
    assert grim.grim_consistent(to_number("5.18"), 28)
    assert grim.grim_consistent(to_number("5.2"), 28)       # one decimal: always reachable
    assert not grim.grim_informative(to_number("5.2"), 28)


def test_grim_impossible_mean_contradicted():
    f = _run("The mean symptom score was 5.19 \u00b1 1.20 (n = 28 patients).")
    assert [x.status for x in f] == [Verdict.CONTRADICTED]
    assert f[0].source == "check:grim"
    assert f[0].citations[0].quote in text_span("The mean symptom score was 5.19 \u00b1 1.20 (n = 28 patients).").text


def test_grim_possible_mean_verified():
    f = _run("The mean symptom score was 5.18 \u00b1 1.20 (n = 28 patients).")
    assert [x.status for x in f] == [Verdict.VERIFIED]


def test_continuous_measures_not_checked():
    assert _run("Mean age was 5.19 \u00b1 1.20 years (n = 28 patients).") == []
    assert _run("Mean score was 5.19 \u00b1 1.20 (95% CI) in 28 patients per item average.") == []


def test_unknown_n_or_no_integer_evidence_not_checked():
    assert _run("The mean symptom score was 5.19 \u00b1 1.20.") == []
    assert _run("Glucose was 5.19 \u00b1 1.20 (n = 28 patients).") == []


def test_n_too_large_not_checked():
    assert _run("The mean symptom score was 5.19 \u00b1 1.20 (n = 500 patients).") == []


def test_grimmer_impossible_sd():
    # n=5, integer data: mean 3.0 -> sum 15; SD 0.1 impossible (variance 0.01*4 = 0.04 not reachable)
    mean, sd = to_number("3.00"), to_number("0.10")
    assert grim.grimmer_consistent(mean, sd, 5) is False
    assert grim.grimmer_consistent(to_number("3.00"), to_number("1.58"), 5) is True   # 1,2,3,4,5 -> SD 1.5811
    f = _run("The mean symptom score was 3.00 \u00b1 0.10 SD (n = 5 patients).")
    assert [x.summary.split(":")[0] for x in f] == ["GRIM", "GRIMMER"]
    assert f[1].status == Verdict.CONTRADICTED


def test_grimmer_needs_sd_label():
    assert not any("GRIMMER" in x.summary for x in _run("The mean symptom score was 3.00 \u00b1 0.10 (n = 5 patients)."))
    assert not any("GRIMMER" in x.summary for x in _run("The mean score was 3.00 \u00b1 0.10 SE (n = 5 patients)."))


def test_sample_size_stated_before_the_mean_is_used():
    """Regression: the pattern held a literal backspace where a word boundary was meant and never matched."""
    before = _run("Among 28 patients the mean symptom score was 5.19 ± 1.20.")
    labelled = _run("With n = 28, the mean symptom score was 5.19 ± 1.20.")
    assert [x.status for x in before] == [Verdict.CONTRADICTED]
    assert [x.status for x in labelled] == [Verdict.CONTRADICTED]
