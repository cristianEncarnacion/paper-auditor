"""
Citation guard tests.

@author Cristian Encarnacion
"""
from auditor.models import Citation
from auditor.verify.citations import check_citation, guard, normalize


def test_exact_quote_survives(store):
    c = check_citation(Citation(span_id="paper.pdf#p5:L10-L14", quote="from 0.534 to 0.581"), store)
    assert c is not None and c.quote == "from 0.534 to 0.581"


def test_fabricated_quote_is_dropped(store):
    kept, removed = guard([Citation(span_id="paper.pdf#p5:L10-L14",
                                    quote="the score doubled the predictive accuracy")], store)
    assert kept == [] and removed == 1


def test_unknown_span_is_dropped_when_quote_absent(store):
    kept, removed = guard([Citation(span_id="paper.pdf#p99:L1-L2", quote="totally invented")], store)
    assert kept == [] and removed == 1


def test_wrong_span_id_is_repaired(store):
    c = check_citation(Citation(span_id="paper.pdf#p1:L1-L4", quote="cumulative incidence was 6.8%"), store)
    assert c is not None and c.span_id == "paper.pdf#p5:L10-L14"


def test_hyphen_break_and_case_are_normalised(store):
    c = check_citation(Citation(span_id="paper.pdf#p1:L1-L4", quote="prediction of Type 2 diabetes"), store)
    assert c is not None
    assert c.quote in store.get("paper.pdf#p1:L1-L4").text


def test_returned_quote_is_always_verbatim_substring(store):
    c = check_citation(Citation(span_id="paper.pdf#p5:L10-L14",
                                quote="adding the genotype score increased the c statistic from 0.534"), store)
    assert c is not None and c.quote in store.get(c.span_id).text


def test_unicode_dashes():
    assert normalize("1.05–1.44") == normalize("1.05-1.44")
