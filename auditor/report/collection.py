"""
Cross-paper collection summary: conflicting findings, shared data (cohorts and repositories
detected with regex in each paper's spans), further evidence needed, a table of all papers with
recommendation and cost, and an index linking to every dossier.

@author Cristian Encarnacion
"""
from __future__ import annotations

import json
import logging
from html import escape
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote as url_quote

from auditor.constants import COLLECTION_BASENAME, DOSSIER_HTML, DOSSIER_MD, EVIDENCE_JSON
from auditor.evidence import detect_datasets
from auditor.models import CollectionSummary, Dossier, EvidenceStore
from auditor.report.assets import CSS, font_css
from auditor.report.common import (
    ALLOWED_VERDICTS,
    URL_SAFE_CHARS,
    VERDICT_CSS,
    content_security_policy,
    counter_text,
    fmt_seconds,
    fmt_usd,
    safe_href,
    verdict_counts,
)

logger = logging.getLogger(__name__)

MIN_PAPERS_SHARED = 2
NONE_MD = "_None reported._"
PAPER_COLUMNS = ("Paper", "Recommendation", "Claims", "Time", "Cost")
NONE_HTML = '<p class="empty">None reported.</p>'


def _datasets_per_paper(dossiers: list[Dossier], out_dir: Path) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for d in dossiers:
        path = out_dir / d.paper_id / EVIDENCE_JSON
        if not path.exists():
            result[d.paper_id] = []
            continue
        try:
            store = EvidenceStore.model_validate_json(path.read_text(encoding="utf-8"))
            result[d.paper_id] = detect_datasets(store)
        except (OSError, ValueError) as exc:
            logger.warning("Could not read %s: %s", path, exc)
            result[d.paper_id] = []
    return result


def _shared(per_paper: dict[str, list[str]]) -> dict[str, list[str]]:
    by_dataset: dict[str, list[str]] = {}
    for paper_id, datasets in per_paper.items():
        for ds in datasets:
            by_dataset.setdefault(ds, []).append(paper_id)
    return {ds: papers for ds, papers in sorted(by_dataset.items()) if len(papers) >= MIN_PAPERS_SHARED}


def _paper_rows(dossiers: list[Dossier]) -> list[dict[str, Any]]:
    return [{"paper_id": d.paper_id, "title": d.title, "recommendation": d.recommendation.value,
             "recommendation_confidence": d.recommendation_confidence, "verdicts": counter_text(d),
             "counts": verdict_counts(d), "n_claims": len(d.claims),
             "seconds": d.stats.seconds, "cost_usd": d.stats.cost_usd,
             "input_tokens": d.stats.input_tokens, "output_tokens": d.stats.output_tokens,
             "dossier_html": _link(d.paper_id, DOSSIER_HTML), "dossier_md": _link(d.paper_id, DOSSIER_MD)}
            for d in dossiers]


def _link(paper_id: str, file_name: str) -> str:
    """Relative link to a dossier; folder names with spaces or brackets stay valid in Markdown and HTML."""
    return url_quote(f"{paper_id}/{file_name}", safe=URL_SAFE_CHARS)


def _time_text(totals: dict[str, float]) -> str:
    """Wall-clock time of the run when known; the sum over papers is larger when they ran in parallel."""
    summed = f"{fmt_seconds(totals['seconds'])} summed over the papers"
    if totals.get("wall_seconds"):
        return f"{fmt_seconds(totals['wall_seconds'])} of wall-clock time ({summed}, which ran in parallel)"
    return summed


def _md(summary: CollectionSummary, rows: list[dict[str, Any]], per_paper: dict[str, list[str]],
        shared: dict[str, list[str]], totals: dict[str, float]) -> str:
    def bullets(items: list[str]) -> list[str]:
        return [f"- {' '.join(x.split())}" for x in items] or [NONE_MD]

    out = ["# Collection summary", "", f"{len(rows)} papers reviewed · {_time_text(totals)} · "
           f"total cost {fmt_usd(totals['cost_usd'])}", "",
           "## Papers", "", "| Paper | Recommendation | Claims | Time | Cost |", "|---|---|---|---|---|"]
    for r in rows:
        title = (r["title"] or r["paper_id"]).replace("|", "/")
        out.append(f"| [{title}]({r['dossier_md']}) | {r['recommendation']} ({r['recommendation_confidence']}) | "
                   f"{r['verdicts']} | {fmt_seconds(r['seconds'])} | {fmt_usd(r['cost_usd'])} |")
    out += ["", "## Conflicting findings", ""] + bullets(summary.conflicting_findings)
    out += ["", "## Shared data", ""] + bullets(summary.shared_data)
    out += ["", "### Datasets and cohorts detected in the files", ""]
    out += [f"- {ds}: {', '.join(papers)}" for ds, papers in shared.items()] or \
        ["_No dataset or cohort appears in more than one paper._"]
    for paper_id, datasets in per_paper.items():
        out.append(f"- `{paper_id}`: {', '.join(datasets) or 'none detected'}")
    out += ["", "## Further evidence needed", ""] + bullets(summary.further_evidence_needed)
    out += ["", "## Index", ""] + [f"- [{r['paper_id']}]({r['dossier_html']})" for r in rows]
    return "\n".join(out) + "\n"


def _table(label: str, inner: str) -> str:
    """A horizontally scrollable, keyboard-reachable table region (WCAG 2.1.1 / 1.4.10)."""
    return f'<div class="tablewrap" tabindex="0" role="group" aria-label="{escape(label)}"><table>{inner}</table></div>'


def _minibar(r: dict[str, Any]) -> str:
    total = max(r.get("n_claims") or 0, 1)
    spans = "".join(f'<span class="{VERDICT_CSS[v]}" style="width:{100 * r["counts"].get(v, 0) / total:.1f}%"></span>'
                    for v in ALLOWED_VERDICTS)
    return f'<div class="minibar" aria-hidden="true">{spans}</div>'


def _html(summary: CollectionSummary, rows: list[dict[str, Any]], per_paper: dict[str, list[str]],
          shared: dict[str, list[str]], totals: dict[str, float]) -> str:
    def e(x: object) -> str:
        return escape(" ".join(str(x).split()), quote=True)

    def ul(items: list[str]) -> str:
        return "<ul>" + "".join(f"<li>{e(x)}</li>" for x in items) + "</ul>" if items else NONE_HTML

    table = "".join(
        f'<tr><td><a href="{e(safe_href(r["dossier_html"]))}">{e(r["title"] or r["paper_id"])}</a>'
        f'<div class="muted">{e(r["paper_id"])}</div></td>'
        f'<td><span class="badge r-{e(r["recommendation"].split()[0])}">{e(r["recommendation"])}</span>'
        f'<div class="muted">{e(r["recommendation_confidence"].capitalize())} confidence</div></td>'
        f'<td>{_minibar(r)}<div class="muted">{e(r["verdicts"])}</div></td>'
        f'<td class="nowrap">{e(fmt_seconds(r["seconds"]))}</td>'
        f'<td class="nowrap">{e(fmt_usd(r["cost_usd"]))}</td></tr>'
        for r in rows)
    head = "".join(f'<th scope="col">{name}</th>' for name in PAPER_COLUMNS)
    papers_table = _table("Papers reviewed", f"<thead><tr>{head}</tr></thead><tbody>{table}</tbody>")
    shared_rows = "".join(f"<tr><td>{e(ds)}</td><td>{e(', '.join(p))}</td></tr>" for ds, p in shared.items())
    shared_table = (_table("Datasets shared between papers", f"<tbody>{shared_rows}</tbody>")
                    if shared_rows else NONE_HTML)
    detected = "".join(f'<tr><td>{e(pid)}</td><td>{e(", ".join(ds) or "none detected")}</td></tr>'
                       for pid, ds in per_paper.items())
    detected_table = _table("Datasets detected per paper", f"<tbody>{detected}</tbody>")
    toc = "".join(f'<li><a href="#{a}"><span>{n}</span>{t}</a></li>' for n, (a, t) in enumerate(
        [("papers", "Papers"), ("conflicts", "Conflicting findings"), ("shared", "Shared data"),
         ("further", "Further evidence needed")], 1))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{content_security_policy()}">
<meta name="referrer" content="no-referrer"><meta name="color-scheme" content="light dark">
<title>Collection summary</title><style>{font_css()}{CSS}</style></head><body>
<a class="skip" href="#papers">Skip to the papers</a><div class="shell">
<header class="rail"><div class="pid">Collection</div><h1>Review of {len(rows)} papers</h1>
<div class="facts"><p>{e(_time_text(totals))}</p>
<p>{e(fmt_usd(totals['cost_usd']))} in model costs in total</p></div>
<nav class="toc" aria-label="Sections"><ol>{toc}</ol></nav></header>
<main class="read wide">
<section id="papers"><h2><span class="num">1.</span>Papers</h2>{papers_table}</section>
<section id="conflicts"><h2><span class="num">2.</span>Conflicting findings</h2>
{ul(summary.conflicting_findings)}</section>
<section id="shared"><h2><span class="num">3.</span>Shared data</h2>{ul(summary.shared_data)}
<h3>Datasets and cohorts in more than one paper</h3>{shared_table}
<h3>Detected per paper</h3>{detected_table}</section>
<section id="further"><h2><span class="num">4.</span>Further evidence needed</h2>
{ul(summary.further_evidence_needed)}</section>
<footer>Generated by Paper Auditor.</footer></main></div></body></html>
"""


def write_collection(summary: CollectionSummary, dossiers: list[Dossier], out_dir: Path,
                     wall_seconds: Optional[float] = None) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    per_paper = _datasets_per_paper(dossiers, out_dir)
    shared = _shared(per_paper)
    rows = _paper_rows(dossiers)
    totals = {"seconds": round(sum(d.stats.seconds for d in dossiers) + summary.stats.seconds, 2),
              "cost_usd": round(sum(d.stats.cost_usd for d in dossiers) + summary.stats.cost_usd, 5)}
    if wall_seconds:
        totals["wall_seconds"] = round(wall_seconds, 2)
    payload = {**summary.model_dump(mode="json"), "papers": rows, "datasets_detected": per_paper,
               "datasets_shared": shared, "totals": totals}
    base = out_dir / COLLECTION_BASENAME
    base.with_suffix(".json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    base.with_suffix(".md").write_text(_md(summary, rows, per_paper, shared, totals), encoding="utf-8")
    base.with_suffix(".html").write_text(_html(summary, rows, per_paper, shared, totals), encoding="utf-8")
    logger.info("Collection summary written to %s.{json,md,html}", base)
