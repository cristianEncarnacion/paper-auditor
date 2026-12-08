"""
Tests for the totals check.

@author Cristian Encarnacion
"""
from auditor.checks import totals
from auditor.models import Span, SpanKind, Verdict
from tests.checks.conftest import PAPERS_DIR, csv_row_spans, pdf_page_spans, row_span, store_of, text_span

MEIGS = "01_Meigs_2008_Type_2_Diabetes"
RISK_TEXT = ("Among the 2434 participants at risk, 24.9% had a low genotype score, 64.2% had a medium score, "
             "and 11.0% had a high score.")


def _fig_rows(counts=(605, 1562, 267)):
    return [row_span("data/fig.csv", i, {"genotype_score_min": a, "participants_at_risk": c, "incident_cases": d})
            for i, (a, c, d) in enumerate(zip((7, 16, 21), counts, (41, 169, 45), strict=True), 1)]


def test_total_row_sums_verified_and_contradicted():
    rows = [{"group": "A", "n": 10, "mean_age": 40.5}, {"group": "B", "n": 15, "mean_age": 50.1},
            {"group": "Total", "n": 25, "mean_age": 46.0}]
    f = totals.check(store_of(*[row_span("data/t.csv", i, r) for i, r in enumerate(rows, 1)]), [])
    assert [x.status for x in f] == [Verdict.VERIFIED]            # mean_age never summed
    rows[2]["n"] = 27
    f = totals.check(store_of(*[row_span("data/t.csv", i, r) for i, r in enumerate(rows, 1)]), [])
    assert [x.status for x in f] == [Verdict.CONTRADICTED]
    assert "27" in f[0].citations[0].quote


def test_stated_n_and_percentages_verified():
    f = totals.check(store_of(text_span(RISK_TEXT, page=6), *_fig_rows()), [])
    statuses = [x.status for x in f]
    assert Verdict.VERIFIED in statuses and Verdict.CONTRADICTED not in statuses
    assert any("percentages" in x.summary for x in f)
    column = [x for x in f if "participants_at_risk" in x.summary and "adds up" in x.summary]
    assert column and {c.span_id for c in column[0].citations} >= {"paper.pdf#p6:L1-L1", "data/fig.csv#R1"}


def test_altered_percentage_contradicted():
    f = totals.check(store_of(text_span(RISK_TEXT.replace("64.2%", "54.2%"), page=6), *_fig_rows()), [])
    bad = [x for x in f if x.status == Verdict.CONTRADICTED]
    assert len(bad) == 1 and "54.2" in bad[0].expected


def test_column_not_equal_to_n_emits_nothing():
    f = totals.check(store_of(text_span(RISK_TEXT, page=6), *_fig_rows((605, 1562, 300))), [])
    assert not [x for x in f if "participants_at_risk" in x.summary]


def test_markdown_data_table_with_total():
    md = "| group | n |\n|---|---|\n| A | 10 |\n| B | 15 |\n| Total | 26 |"
    span = Span(id="data/t.xlsx#S1", kind=SpanKind.DATA_TABLE, file="data/t.xlsx", text=md)
    f = totals.check(store_of(span), [])
    assert [x.status for x in f] == [Verdict.CONTRADICTED]


def test_real_meigs_verified():
    path = PAPERS_DIR / MEIGS / "data" / "figure_1b_diabetes_incidence_counts.csv"
    spans = pdf_page_spans(MEIGS, pages=range(6, 7)) + csv_row_spans(path, "data/figure_1b_diabetes_incidence_counts.csv")
    f = totals.check(store_of(*spans), [])
    assert not [x for x in f if x.status == Verdict.CONTRADICTED]
    assert any("participants_at_risk" in x.summary and "2434" in x.summary for x in f)
    assert any("percentages" in x.summary for x in f)
