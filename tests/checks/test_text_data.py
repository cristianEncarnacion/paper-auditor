"""
Tests for the text_data check and its tolerant data reader.

@author Cristian Encarnacion
"""
from auditor.checks import text_data
from auditor.models import Claim, ClaimType, ReportedValue, Span, SpanKind, Verdict
from tests.checks.conftest import PAPERS_DIR, csv_row_spans, row_span, store_of, text_span

ROW = {"model": "Sex", "c_statistic_without_score": 0.534, "c_statistic_with_score": 0.581,
       "p_value_for_difference": 0.01}
OTHER = {"model": "Clinical risk factors", "c_statistic_without_score": 0.900, "c_statistic_with_score": 0.901,
         "p_value_for_difference": 0.49}
SENTENCE = "Adding the score increased the C statistic from 0.534 to 0.581 in the model with sex."


def _claim(value=0.581, name="c statistic with score", span_id="paper.pdf#p5:L1-L1"):
    return Claim(claim_id="C1", text="The score improved the c statistic of the sex model.", quote=SENTENCE,
                 type=ClaimType.QUANTITATIVE,
                 reported_values=[ReportedValue(name=name, value=value, span_id=span_id)])


def _store():
    return store_of(text_span(SENTENCE, page=5), row_span("data/t3.csv", 1, ROW), row_span("data/t3.csv", 2, OTHER))


def test_value_verified():
    f = text_data.check(_store(), [_claim()])
    assert [x.status for x in f] == [Verdict.VERIFIED]
    assert f[0].source == "check:text_data" and f[0].claim_ids == ["C1"]
    assert {c.span_id for c in f[0].citations} == {"paper.pdf#p5:L1-L1", "data/t3.csv#R1"}


def test_altered_value_contradicted():
    f = text_data.check(_store(), [_claim(0.591)])
    assert [x.status for x in f] == [Verdict.CONTRADICTED]
    assert f[0].observed == "0.581"


def test_value_present_elsewhere_is_not_contradicted():
    f = text_data.check(_store(), [_claim(0.901)])     # exists in the Clinical row: ambiguous, no finding
    assert not [x for x in f if x.status == Verdict.CONTRADICTED]


def test_generic_or_unmatched_names_ignored():
    assert text_data.check(_store(), [_claim(name="p")]) == []
    assert text_data.check(_store(), [_claim(name="hazard ratio")]) == []


def test_row_label_must_appear_in_claim():
    claim = _claim(0.591)
    claim.text, claim.quote = "The score improved prediction.", "The score improved prediction."
    assert text_data.check(_store(), [claim]) == []


def test_reader_handles_three_shapes():
    cells = [Span(id="data/x.csv#R1:col_a", kind=SpanKind.DATA_CELL, file="data/x.csv", text="col_a=5"),
             Span(id="data/x.csv#R1:col_b", kind=SpanKind.DATA_CELL, file="data/x.csv", text="7")]
    row = row_span("data/y.csv", 1, {"name": "Affected people, one from each family", "n": 30})
    tsv = Span(id="data/z.csv#ALL", kind=SpanKind.DATA_TABLE, file="data/z.csv", text="a\tb\nx\t1\ny\t2")
    md = Span(id="data/m.csv#ALL", kind=SpanKind.DATA_TABLE, file="data/m.csv", text="| a | b |\n|---|---|\n| x | 1 |")
    preview = Span(id="data/p.csv#ALL", kind=SpanKind.DATA_TABLE, file="data/p.csv",
                   text="ALL: 900 rows x 2 columns\ncolumns: a | b\nfirst rows:\nx | 1")
    tables = {t.key[0]: t for t in text_data.read_tables(store_of(*cells, row, tsv, md, preview))}
    assert set(tables) == {"data/x.csv", "data/y.csv", "data/z.csv", "data/m.csv"}
    assert tables["data/x.csv"].rows[0].cells["col_b"].value == "7"
    assert tables["data/y.csv"].rows[0].cells["name"].value == "Affected people, one from each family"
    assert [r.cells["b"].value for r in tables["data/z.csv"].rows] == ["1", "2"]
    ref = tables["data/m.csv"].rows[0].cells["b"]
    assert ref.span.text[ref.start:ref.end] == "1"


def test_real_meigs_table_3():
    path = PAPERS_DIR / "01_Meigs_2008_Type_2_Diabetes" / "data" / "table_3_model_discrimination.csv"
    if not path.exists():
        return
    store = store_of(text_span(SENTENCE, page=5), *csv_row_spans(path, "data/table_3_model_discrimination.csv"))
    assert [x.status for x in text_data.check(store, [_claim()])] == [Verdict.VERIFIED]
    assert [x.status for x in text_data.check(store, [_claim(0.591)])] == [Verdict.CONTRADICTED]
