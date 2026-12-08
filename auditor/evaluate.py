"""
Self-evaluation of a finished run: independent re-check of every citation in every dossier
against the saved evidence, plus coverage, verdict mix, time and cost per paper.

    python -m auditor.evaluate outputs [--md outputs/evaluation.md]

These are the numbers reported in the writeup.

@author Cristian Encarnacion
"""
from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from pathlib import Path

from auditor.constants import DOSSIER_JSON as DOSSIER_FILE
from auditor.constants import EVIDENCE_JSON as EVIDENCE_FILE
from auditor.models import Citation, Dossier, EvidenceStore, SpanKind, Verdict
from auditor.verify.citations import check_citation

logger = logging.getLogger(__name__)

DEFAULT_REPORT = "evaluation.md"
ORIGIN_TEXT, ORIGIN_DATA, ORIGIN_SCRIPT, ORIGIN_FIGURE, ORIGIN_UNKNOWN = "text", "data", "script", "figure", "unknown"
ORIGINS = (ORIGIN_TEXT, ORIGIN_DATA, ORIGIN_SCRIPT, ORIGIN_FIGURE, ORIGIN_UNKNOWN)
ORIGIN_LABELS = {ORIGIN_TEXT: "text of the paper, supplements, README and code",
                 ORIGIN_DATA: "rows of the data files",
                 ORIGIN_SCRIPT: "output of scripts the auditor ran",
                 ORIGIN_FIGURE: "figure readings by the vision model",
                 ORIGIN_UNKNOWN: "unknown block"}
DATA_KINDS = frozenset({SpanKind.DATA_CELL, SpanKind.DATA_TABLE})


def _all_citations(d: Dossier) -> list[Citation]:
    cites = [c for a in d.assessments for c in a.citations]
    cites += [c for g in d.gaps for c in g.citations]
    cites += [c for f in d.data_code_check for c in f.citations]
    cites += [r.citation for r in d.resources]     # where the paper names the data and code it cites
    return cites


def _is_exact(citation: Citation, store: EvidenceStore) -> bool:
    """The quote is an exact substring of the evidence block the citation names."""
    span = store.get(citation.span_id)
    checked = check_citation(citation, store)
    return bool(span and checked and checked.span_id == citation.span_id and citation.quote in span.text)


def _origin(citation: Citation, store: EvidenceStore) -> str:
    """What kind of evidence a citation points to: the authors' text, their data, or something we produced."""
    span = store.get(citation.span_id)
    if span is None:
        return ORIGIN_UNKNOWN
    if span.kind == SpanKind.COMPUTED:
        return ORIGIN_SCRIPT
    if span.kind == SpanKind.PAGE_IMAGE:
        return ORIGIN_FIGURE
    return ORIGIN_DATA if span.kind in DATA_KINDS else ORIGIN_TEXT


def evaluate_paper(paper_out: Path) -> dict:
    d = Dossier.model_validate_json((paper_out / DOSSIER_FILE).read_text(encoding="utf-8"))
    store = EvidenceStore.model_validate_json((paper_out / EVIDENCE_FILE).read_text(encoding="utf-8"))
    cites = _all_citations(d)
    exact = sum(1 for c in cites if _is_exact(c, store))
    anchored = sum(1 for claim in d.claims
                   if any(_is_exact(Citation(span_id=sid, quote=claim.quote), store) for sid in claim.span_ids))
    origins = Counter(_origin(c, store) for c in cites)
    verdicts = Counter(a.verdict.value for a in d.assessments)
    return {
        "paper_id": d.paper_id,
        "claims": len(d.claims),
        "claims_anchored": anchored,
        "claims_with_citation": sum(1 for a in d.assessments if a.citations),
        "citations": len(cites),
        "citations_verbatim": exact,
        **{f"cites_{name}": origins.get(name, 0) for name in ORIGINS},
        "citations_removed_by_guard": d.citations_removed,
        **{v.value: verdicts.get(v.value, 0) for v in Verdict},
        "findings": len(d.data_code_check),
        "repro_ran": sum(1 for r in d.repro_attempts if r.ran),
        "repro_attempted": len(d.repro_attempts),
        "recommendation": d.recommendation.value,
        "seconds": d.stats.seconds,
        "cost_usd": round(d.stats.cost_usd, 4),
    }


def to_markdown(rows: list[dict]) -> str:
    if not rows:
        return "No dossiers found.\n"
    cols = list(rows[0].keys())
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(str(r[c]) for c in cols) + " |" for r in rows]
    total_c = sum(r["citations"] for r in rows)
    total_ok = sum(r["citations_verbatim"] for r in rows)
    by_origin = ", ".join(f"{ORIGIN_LABELS[name]} {sum(r[f'cites_{name}'] for r in rows)}" for name in ORIGINS)
    anchored, claims = sum(r["claims_anchored"] for r in rows), sum(r["claims"] for r in rows)
    lines += ["", f"- Citations that are exact substrings of the evidence block they cite: {total_ok}/{total_c}"
                  f" ({100 * total_ok / total_c:.1f}%)" if total_c else "- No citations",
              f"- Where those citations point: {by_origin}",
              f"- Claims anchored to an exact quote of the paper: {anchored}/{claims}",
              f"- Mean time per paper: {sum(r['seconds'] for r in rows) / len(rows):.1f} s",
              f"- Mean cost per paper: ${sum(r['cost_usd'] for r in rows) / len(rows):.3f}"]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("outputs", type=Path)
    parser.add_argument("--md", type=Path, default=None)
    args = parser.parse_args()
    folders = [p for p in sorted(args.outputs.iterdir()) if p.is_dir()]
    rows = [evaluate_paper(p) for p in folders if (p / DOSSIER_FILE).exists() and (p / EVIDENCE_FILE).exists()]
    report = to_markdown(rows)
    if len(rows) < len(folders):
        report += f"- Folders without a complete dossier: {len(folders) - len(rows)}\n"
    target = args.md or args.outputs / DEFAULT_REPORT
    target.write_text(report, encoding="utf-8")
    (target.with_suffix(".json")).write_text(json.dumps(rows, indent=2), encoding="utf-8")
    logger.info("Evaluation written to %s", target)
    print(report)  # noqa: T201  (CLI output)


if __name__ == "__main__":
    main()
