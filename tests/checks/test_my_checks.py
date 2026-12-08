"""
Tests for statcheck, CI checks, group difference / binomial SE and corrections:
synthetic cases plus the real starter papers.

@author Cristian Encarnacion
"""
import pytest

from auditor.checks import ci_check, corrections, groupdiff, run_checks, statcheck
from auditor.models import Claim, ClaimType, EvidenceStore, Span, SpanKind, Verdict
from tests.checks.real_papers import MATHYS, MEIGS, STRITTMATTER, paper_store


def store_of(*texts: str) -> EvidenceStore:
    return EvidenceStore(paper_id="demo", spans=[
        Span(id=f"paper.pdf#p1:L{i}-L{i}", kind=SpanKind.TEXT, file="paper.pdf", page=1, line_start=i, line_end=i,
             text=t) for i, t in enumerate(texts, 1)])


def statuses(findings, source=None):
    return [(f.source, f.status) for f in findings if source is None or f.source == source]


def quotes_are_verbatim(store, findings):
    for f in findings:
        for c in f.citations:
            assert c.quote in store.get(c.span_id).text, c


# --------------------------------------------------------------------------- statcheck
@pytest.mark.parametrize("text,status,severity", [
    ("t(28) = 2.20, p = .036", Verdict.VERIFIED, 3),          # consistent
    ("t(28) = 2.20, p = .36", Verdict.CONTRADICTED, 1),       # inconsistent + significance flip
    ("t(28) = 2.20, p = .030", Verdict.CONTRADICTED, 2),      # inconsistent, still significant
    ("Z = 2.44, P = 0.014", Verdict.VERIFIED, 3),             # borderline rounding: 2.445 -> p = 0.01449
    ("F(2, 45) = 3·41, P<0·05", Verdict.VERIFIED, 3),          # Lancet decimal point
    ("χ2(1) = 3.2, p < .05", Verdict.CONTRADICTED, 1),        # p = .074
])
def test_statcheck(text, status, severity):
    store = store_of(text)
    found = statcheck.check(store, [])
    assert [(f.status, f.severity) for f in found] == [(status, severity)]
    quotes_are_verbatim(store, found)


def test_statcheck_one_tailed():
    assert statcheck.check(store_of("one-tailed t(28) = 2.20, p = .018"), [])[0].status == Verdict.VERIFIED


# --------------------------------------------------------------------------- CI
def test_ci_asymmetric_ratio_is_centred_on_log_scale():
    found = ci_check.check(store_of("odds ratio 2.60 (95% CI, 1.68 to 4.02)"), [])
    assert statuses(found) == [("check:ci", Verdict.VERIFIED)]


def test_ci_off_centre_ratio_is_flagged():
    found = ci_check.check(store_of("hazard ratio 1.90 (95% CI, 1.68 to 4.02)"), [])
    assert statuses(found) == [("check:ci", Verdict.CONTRADICTED)]


def test_ci_p_mismatch_flips_significance():
    found = ci_check.check(store_of("odds ratio 1.50 (95% CI 1.20–1.88), P = 0.20"), [])
    assert [(f.status, f.severity) for f in found] == [(Verdict.CONTRADICTED, 1)]


def test_ci_p_consistent_labeled():
    assert statuses(ci_check.check(store_of("odds ratio 1.20 (95% CI 1.00–1.44), P = 0.054"), [])) == \
        [("check:ci", Verdict.VERIFIED)]


def test_unlabelled_table_p_never_accuses():
    text = "1.11 (0.90–1.36) 0.32\n1.15 (0.96–1.39) 0.14\n1.50 (1.20–1.88) 0.60"
    found = ci_check.check(store_of(text), [])
    assert statuses(found) == [("check:ci", Verdict.VERIFIED)]       # 2 consistent rows aggregated
    assert len(found[0].citations) == 2


def test_linear_scale_c_statistic():
    assert statuses(ci_check.check(store_of("C statistic 0.534 (95% CI 0.502–0.565)"), [])) == \
        [("check:ci", Verdict.VERIFIED)]


# --------------------------------------------------------------------------- group difference
STRITT_TEXT = ("one randomly selected familial Alzheimer disease patient from each of 30 families and from 91 "
               "controls showed that the frequency of the APOE-e4 allele in\nthe 30 patients (0.50 ± 0.06) differed "
               "significantly from the\nfrequency found in the 91 controls (0.16 ± 0.03; Z = 2.44, P\n= 0.014).")


def test_groupdiff_strittmatter_synthetic():
    store = store_of(STRITT_TEXT)
    found = groupdiff.check(store, [])
    diff = [f for f in found if f.source == "check:groupdiff"]
    assert [(f.status, f.severity) for f in diff] == [(Verdict.CONTRADICTED, 2)]
    assert "5.07" in diff[0].summary
    se = [f for f in found if f.source == "check:binomial_se"]
    assert [f.status for f in se] == [Verdict.VERIFIED, Verdict.VERIFIED]
    quotes_are_verbatim(store, found)


def test_groupdiff_consistent_z():
    found = groupdiff.check(store_of("group A 0.50 ± 0.06 vs group B 0.16 ± 0.03 (Z = 5.07, P < 0.001)"), [])
    assert statuses(found, "check:groupdiff") == [("check:groupdiff", Verdict.VERIFIED)]


def test_groupdiff_p_only_without_n_is_silent():
    text = "score was 17.7±2.7 among subjects with diabetes and 17.1±2.6 among those without (P<0.001)"
    assert groupdiff.check(store_of(text), []) == []


# --------------------------------------------------------------------------- corrections
def test_corrections_link_claims_and_never_contradict():
    store = store_of("Table 2 shows rs864745 JAZF1 7 Intron 1 T 1.10 4.6×10−5 Zeggini")
    store.spans.append(Span(id="supplements/correction.pdf#p1:L1-L4", kind=SpanKind.TEXT,
                            file="supplements/correction.pdf", page=1,
                            text="CORRECTION\nIn Table 2, in the data for rs864745, the value under Published P Value "
                                 "should read 4.6×10−5\n. In Figure\n1, Panel A, the curves are incorrect relative to the y axis."))
    claim = Claim(claim_id="C1", text="Variants in Table 2 are associated with diabetes.", quote="x",
                  type=ClaimType.ASSOCIATION)
    found = corrections.check(store, [claim])
    assert {f.status for f in found} == {Verdict.CANNOT_BE_ASSESSED}
    table = next(f for f in found if "Table 2" in f.summary)
    assert table.claim_ids == ["C1"] and "already prints the corrected value" in table.observed
    assert any("Figure 1" in f.summary for f in found)
    quotes_are_verbatim(store, found)


# --------------------------------------------------------------------------- real papers
@pytest.fixture(scope="module")
def real():
    if not STRITTMATTER.exists():
        pytest.skip("starter papers not available")
    return {p.name: paper_store(p) for p in (MEIGS, STRITTMATTER, MATHYS)}


def test_real_strittmatter_z_contradicted(real):
    store = real[STRITTMATTER.name]
    found = run_checks(store, [])
    diff = [f for f in found if f.source == "check:groupdiff"]
    assert len(diff) == 1 and diff[0].status == Verdict.CONTRADICTED and diff[0].severity == 2
    assert "2.44" in diff[0].expected and "5.07" in diff[0].summary
    stat = [f for f in found if f.source == "check:statcheck"]   # abstract + results merged into one
    assert [f.status for f in stat] == [Verdict.VERIFIED] and len(stat[0].citations) == 2
    quotes_are_verbatim(store, found)


def test_real_meigs_ci_and_correction(real):
    store = real[MEIGS.name]
    found = run_checks(store, [])
    assert not [f for f in found if f.source in ("check:ci", "check:statcheck", "check:groupdiff")
                and f.status == Verdict.CONTRADICTED]
    assert sum(f.status == Verdict.VERIFIED for f in found if f.source == "check:ci") >= 5
    notes = [f for f in found if f.source == "check:corrections"]
    assert any("Table 2" in f.summary for f in notes) and any("Figure 1" in f.summary for f in notes)
    quotes_are_verbatim(store, found)
    assert [f.finding_id for f in found] == [f"B{i:02d}" for i in range(1, len(found) + 1)]


def test_real_mathys_correction(real):
    found = corrections.check(real[MATHYS.name], [])
    assert any("Supplementary Table 2" in f.summary for f in found)


def test_run_checks_links_claims_by_span_and_number(real):
    store = real[STRITTMATTER.name]
    span = next(s for s in store.spans if "(0.16 ± 0.03; Z = 2.44" in s.text)
    numeric = Claim(claim_id="C7", text="e4 frequency 0.50 in patients vs 0.16 in controls", quote="(0.50 ± 0.06)",
                    type=ClaimType.QUANTITATIVE, span_ids=[span.id])
    verbal = Claim(claim_id="C8", text="APOE e4 is associated with familial AD", quote="differed significantly",
                   type=ClaimType.ASSOCIATION, span_ids=[span.id])
    found = run_checks(store, [numeric, verbal])
    diff = next(f for f in found if f.source == "check:groupdiff")
    assert "C7" in diff.claim_ids and "C8" not in diff.claim_ids   # same span is not enough


# --------------------------------------------------------------------------- review regressions
@pytest.mark.parametrize("text", [
    "OR 1.50 (95% CI 1.20 to 1.88), P < .10",                                    # bound does not decide α = .05
    "Mean difference adjusted for age or sex: -2.00 (95% CI -3.00 to -1.00)",   # "or" is not odds ratio
    "Percentile bootstrap OR 2.00 (95% CI 1.20 to 5.00)",                       # asymmetric CI method
])
def test_ci_no_false_contradiction(text):
    assert all(f.status != Verdict.CONTRADICTED for f in ci_check.check(store_of(text), []))


@pytest.mark.parametrize("text", [
    "Z = 2.44. The primary outcome had P = 0.50.",                 # p of another sentence
    "One-sided (H1: effect < 0), Z = 2.00, p = .977",               # opposite tail
    "Z = 1e309, p = .01; t(10) = 2.23, p = .05",                    # overflow must not crash
])
def test_statcheck_no_false_contradiction(text):
    found = statcheck.check(store_of(text), [])
    assert all(f.status != Verdict.CONTRADICTED for f in found)


@pytest.mark.parametrize("text", [
    "Paired, n=100: 10.00 ± 2.00 SD vs 8.00 ± 2.00 SD, Z=10.00",   # covariance unknown
    "1.0 ± 0.001 vs 1.00 ± 0.001, Z=0.00",                          # means may be equal
])
def test_groupdiff_no_false_contradiction(text):
    assert all(f.status != Verdict.CONTRADICTED for f in groupdiff.check(store_of(text), []))


def test_postponed_n_belongs_to_its_group():
    from auditor.checks.parse import parse_plus_minus
    items = parse_plus_minus("allele frequency 0.50 ± 0.06 (n=30) vs 0.16 ± 0.03 (n=91), Z = 2.44, P = 0.014")
    assert [i.n for i in items] == [30, 91]


def test_long_whitespace_is_fast():
    import time
    text = "1.11 (0.90–1.36)" + " " * 20000 + "X"
    start = time.perf_counter()
    ci_check.check(store_of(text), [])
    assert time.perf_counter() - start < 1.0
