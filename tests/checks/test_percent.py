"""
Tests for the percent check (text proportions, PDF "n (pct)" tables, data n/N fields).

@author Cristian Encarnacion
"""
from auditor.checks import percent
from auditor.models import EvidenceStore, Verdict
from tests.checks.conftest import PAPERS_DIR, csv_row_spans, pdf_page_spans, store_of, text_span

MEIGS = "01_Meigs_2008_Type_2_Diabetes"
TABLE_HEADER = "Allele group No Diabetes Diabetes\nno. of patients (%) %\n"
N_NO, N_YES = 2000, 250                     # constant denominators of the synthetic table


def _row(counts):
    cells = []
    for i, n in enumerate(counts):
        total = N_NO if i % 2 == 0 else N_YES
        cells.append(f"{n} ({100.0 * n / total:.1f})")
    return " ".join(cells) + " 10.2 1.11 (0.83–1.48) 0.48"


CLEAN_ROWS = [_row(c) for c in ([1600, 200, 380, 44, 20, 6], [120, 15, 780, 100, 1100, 135],
                                [900, 100, 800, 120, 300, 30], [21, 5, 411, 38, 1568, 207],
                                [160, 11, 800, 103, 1040, 136])]
TYPO_ROW = "17 (80.0) " + _row([17, 2, 380, 44, 1611, 212]).split(" ", 2)[2]


def _run(*texts):
    return percent.check(store_of(*[text_span(t, page=4 + i) for i, t in enumerate(texts)]), [])


def test_text_proportion_verified_and_contradicted():
    ok = _run("Mutations were found in 41 of 605 (6.8%) tumors.")
    assert [f.status for f in ok] == [Verdict.VERIFIED]
    assert ok[0].source == "check:percent"
    bad = _run("Mutations were found in 41 of 605 (8.8%) tumors.")
    assert [f.status for f in bad] == [Verdict.CONTRADICTED]


def test_text_proportion_reverse_order_and_approx_skipped():
    assert _run("In 6.8% (41/605) of cases.")[0].status == Verdict.VERIFIED
    assert _run("nearly 50% (9 of 19) of cases") == []


def test_table_typo_is_flagged_and_others_are_not():
    text = TABLE_HEADER + "\n".join(CLEAN_ROWS[:2] + [TYPO_ROW] + CLEAN_ROWS[2:])
    findings = _run(text)
    bad = [f for f in findings if f.status == Verdict.CONTRADICTED]
    assert len(bad) == 1
    assert "17 (80.0)" in bad[0].citations[0].quote
    assert bad[0].severity == 3
    assert text_span(text).text.find(bad[0].citations[0].quote) >= 0
    assert not [f for f in findings if f.status == Verdict.VERIFIED]


def test_clean_table_is_verified_once():
    findings = _run(TABLE_HEADER + "\n".join(CLEAN_ROWS))
    assert [f.status for f in findings] == [Verdict.VERIFIED]


def test_too_few_rows_or_no_consensus_emits_nothing():
    assert _run("\n".join(CLEAN_ROWS[:2])) == []
    shuffled = ["10 (50.0) 3 (30.0) 4 (40.0)", "20 (10.0) 9 (11.0) 1 (80.0)", "30 (70.0) 5 (5.0) 2 (9.0)"]
    assert _run("\n".join(shuffled)) == []



def _data_store(rows):
    from tests.checks.conftest import row_span
    return store_of(*[row_span("data/t.csv", i, r) for i, r in enumerate(rows, 1)])


def test_data_ratio_fields():
    rows = [{"gene": "TP53", "point_mutation_tumor_count": "37/105", "point_mutation_pct": 35, "any_alteration_pct": 40},
            {"gene": "EGFR", "point_mutation_tumor_count": "15/105", "point_mutation_pct": 14, "any_alteration_pct": 37}]
    findings = percent.check(_data_store(rows), [])
    assert [f.status for f in findings] == [Verdict.VERIFIED]
    rows[1]["point_mutation_pct"] = 41
    findings = percent.check(_data_store(rows), [])
    assert [f.status for f in findings] == [Verdict.CONTRADICTED]
    assert "EGFR" in findings[0].summary


def test_real_meigs_table_2_typo_found():
    spans = pdf_page_spans(MEIGS, pages=range(4, 5))
    findings = percent.check(store_of(*spans), [])
    bad = [f for f in findings if f.status == Verdict.CONTRADICTED and "17 (80.0)" in f.citations[0].quote]
    assert len(bad) == 1 and bad[0].severity == 3
    assert len([f for f in findings if f.status == Verdict.CONTRADICTED and f.source == "check:percent"
                and "table" in f.summary.lower()]) == 1


def test_real_parsons_all_verified():
    path = PAPERS_DIR / "04_Parsons_2008_Glioblastoma" / "data" / "table_2_frequently_altered_genes.csv"
    if not path.exists():
        return
    findings = percent.check(store_of(*csv_row_spans(path, "data/table_2_frequently_altered_genes.csv")), [])
    assert [f.status for f in findings] == [Verdict.VERIFIED]


def test_crlf_and_soft_hyphen_tolerated():
    text = (TABLE_HEADER + "\n".join(CLEAN_ROWS[:3] + [TYPO_ROW])).replace("\n", "\r\n")
    text = text.replace("Diabetes\r\n", "Dia\ufffebetes\r\n")
    bad = [f for f in _run(text) if f.status == Verdict.CONTRADICTED]
    assert len(bad) == 1 and "17 (80.0)" in bad[0].citations[0].quote


def test_a_noun_between_the_count_and_the_percentage_is_still_checked():
    span = text_span("In the app group, 52 of 60 students (78%) completed the program; 30 of 60 controls (50%) did.")
    findings = percent.check(EvidenceStore(paper_id="p", spans=[span]), [])
    assert [(f.status, f.observed) for f in findings] == [(Verdict.CONTRADICTED, "86.67%"), (Verdict.VERIFIED, "50.00%")]


def test_a_confidence_level_after_a_count_is_not_read_as_its_percentage():
    span = text_span("Overall 12 of 20 participants improved (95% CI 0.36 to 0.81).")
    assert percent.check(EvidenceStore(paper_id="p", spans=[span]), []) == []
