"""
Tests for module E (visual reading of figures) with FakeLLM: no network.

@author Cristian Encarnacion
"""
from pathlib import Path

from auditor.figures import check_figures
from auditor.figures.locate import MAX_FIGURE_CHECKS, Figure, FigureGroup, build_groups, find_legends, mentions, select
from auditor.figures.vision import render_page
from auditor.llm import FakeLLM
from auditor.models import Claim, ClaimType, EvidenceStore, SpanKind, Verdict
from auditor.verify.citations import guard
from tests.figures.conftest import MEIGS, STRITTMATTER, pdf_spans

EXAMPLE_PAPER = Path(__file__).resolve().parents[2] / "examples" / "synthetic_trial"

OBS_1B = "Panel B bars read about 6.8%, 10.8% and 16.9% for scores <=15, 16-20 and >=21, rising with score."
OBS_CORR = "Panel A y axis runs 0-100% but both curves peak near 16%, consistent with the notice."


def test_detects_mentions():
    text = "as in Fig. 2 and Figure 1A, see Fig 3b; In Figure\n1, Panel A, the curves; FIG. 4."
    found = [(n, p) for n, p, _, _ in mentions(text)]
    assert found == [("2", None), ("1", "A"), ("3", "B"), ("1", "A"), ("4", None)]
    assert [(n, p) for n, p, _, _ in mentions("Fig. 1 and Table 2")] == [("1", None)]


def test_legends_on_real_papers(meigs_store):
    legends = find_legends(meigs_store)
    assert legends[("paper.pdf", "1")].page == 6
    assert legends[("paper.pdf", "1")].legend_quote.startswith("Figure 1. Distribution of Genotype Score")
    stritt = EvidenceStore(paper_id="03", spans=pdf_spans(STRITTMATTER, "paper.pdf"))
    pages = {n: f.page for (_, n), f in find_legends(stritt).items()}
    assert pages == {"1": 2, "2": 3, "3": 3, "4": 4}


def test_correction_forces_figure_and_maps_claims(meigs_store, meigs_claims):
    groups = build_groups(meigs_store, meigs_claims)
    g = next(g for g in groups if g.figure.number == "1")
    assert g.corrections and "A" in g.panels
    assert "the curves are incorrect relative to the y axis" in g.corrections[0].quote
    assert [c.claim_id for c in g.claims] == ["C1"]


def test_render_real_page(tmp_path):
    png = render_page(EXAMPLE_PAPER / "paper.pdf", 1, tmp_path / "paper_p1.png")   # ships with the repository
    data = png.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 50_000


def test_selection_limit_and_priority():
    def fig(n: int) -> Figure:
        return Figure(file="paper.pdf", number=str(n), page=n, legend_span_id=f"paper.pdf#p{n}:L1-L2",
                      legend_quote="Figure", legend_text="")

    claim = lambda cid, imp: Claim(claim_id=cid, text="t", quote="q", type=ClaimType.DESCRIPTIVE, importance=imp)  # noqa: E731
    groups = [FigureGroup(figure=fig(n), claims=[claim(f"C{n}", 3)]) for n in range(1, 10)]
    groups[8].claims = [claim("C9", 1)]
    groups[7].corrections = [object()]  # correction-mentioned figure first
    chosen = select(groups)
    assert len(chosen) == MAX_FIGURE_CHECKS
    assert [g.figure.number for g in chosen[:2]] == ["8", "9"]


def test_check_figures_adds_traceable_span(meigs_store, meigs_claims, tmp_path):
    llm = FakeLLM([{"figure": "Panel A: distribution by score; panel B: cumulative incidence bars.",
                    "results": [{"claim_id": "C1", "status": "Verified", "observation": OBS_1B, "panel": "B"},
                                {"claim_id": "correction", "status": "Contradicted", "observation": OBS_CORR,
                                 "panel": "A"},
                                {"claim_id": "C99", "status": "Verified", "observation": "not a claim here"}]}])
    findings = check_figures(meigs_store, meigs_claims, MEIGS, tmp_path, llm)

    assert len(llm.calls) == 1 and llm.calls[0]["tier"] == "strong"
    assert (tmp_path / "figures" / "paper_p6.png").is_file()
    span = meigs_store.get("paper.pdf#p6:FIG1")
    assert span and span.kind == SpanKind.PAGE_IMAGE and span.label == "Figure 1" and span.page == 6
    assert span.text.startswith("Visual reading of Figure 1 (page 6): ")
    assert {f.source for f in findings} == {"vision"} and len(findings) == 2
    c1 = next(f for f in findings if f.claim_ids == ["C1"])
    assert c1.status == Verdict.VERIFIED and c1.observed == OBS_1B
    corr = next(f for f in findings if f.finding_id.endswith("correction"))
    assert corr.status == Verdict.CONTRADICTED and corr.claim_ids == []  # documented problem, not a claim verdict
    for f in findings:
        ids = [c.span_id for c in f.citations]
        assert ids[0] == "paper.pdf#p6:FIG1" and ids[1].startswith("paper.pdf#p6:")
        assert f.citations[0].quote in span.text
        kept, removed = guard(f.citations, meigs_store)
        assert removed == 0 and len(kept) == len(f.citations)
    assert any(c.span_id.startswith("supplements/correction.pdf") for c in corr.citations)


def test_invalid_model_answer_gives_no_findings(meigs_store, meigs_claims, tmp_path):
    n_spans = len(meigs_store.spans)
    for answer in ["not json at all", {"results": "oops"}, {"results": [{"claim_id": "C1", "status": "Maybe",
                                                                          "observation": "something long"}]}]:
        assert check_figures(meigs_store, meigs_claims, MEIGS, tmp_path, FakeLLM([answer])) == []
    assert len(meigs_store.spans) == n_spans


def test_llm_exception_and_missing_pdf_do_not_raise(meigs_store, meigs_claims, tmp_path):
    class Boom(FakeLLM):
        def complete_json(self, *args, **kwargs):
            raise RuntimeError("API down")

    assert check_figures(meigs_store, meigs_claims, MEIGS, tmp_path, Boom()) == []
    assert check_figures(meigs_store, meigs_claims, tmp_path / "nowhere", tmp_path, FakeLLM()) == []


def test_no_figures_no_calls(tmp_path):
    llm = FakeLLM()
    assert check_figures(EvidenceStore(paper_id="x"), [], Path("."), tmp_path, llm) == []
    assert llm.calls == []


def test_only_mentions_near_the_quote_link_a_claim(meigs_store):
    from tests.figures.conftest import span_with
    span = span_with(meigs_store, "are shown in Table 3, and in Figure 3 in the Sup")
    claim = Claim(claim_id="C7", text="Discrimination results.", quote="are shown in Table 3",
                  type=ClaimType.QUANTITATIVE, span_ids=[span.id])
    far = Claim(claim_id="C8", text="Unrelated.", quote="this sentence is not in the span at all",
                type=ClaimType.QUANTITATIVE, span_ids=[span.id])
    groups = build_groups(meigs_store, [claim, far])
    linked = {c.claim_id for g in groups for c in g.claims}
    assert "C8" not in linked
