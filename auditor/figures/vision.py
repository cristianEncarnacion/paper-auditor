"""
Visual reading of figures: renders the page that holds each selected figure, shows it to the
strong model, and turns its per-claim reading into traceable evidence.

For every figure read, a PAGE_IMAGE span `paper.pdf#p6:FIG1` is added to the store whose text
is the model's observation ("Visual reading of Figure 1 (page 6): ..."). Every Finding
(source="vision") cites that span with a verbatim fragment AND the figure legend span, plus
the correction notice when one names the figure.

@author Cristian Encarnacion
"""
from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

import pypdfium2 as pdfium

from auditor.constants import MAIN_PDF
from auditor.evidence import put_spans
from auditor.figures.locate import FigureGroup, build_groups, select
from auditor.llm import TIER_STRONG, LLMProtocol
from auditor.models import Citation, Claim, EvidenceStore, Finding, Span, SpanKind, Verdict
from auditor.pdfium_lock import PDFIUM_LOCK

logger = logging.getLogger(__name__)

RENDER_DPI = 150
POINTS_PER_INCH = 72
FIGURES_SUBDIR = "figures"
MAX_PARALLEL_CALLS = 3
MAX_TOKENS = 3000
MIN_OBSERVATION_CHARS = 10
QUOTE_MAX_CHARS = 300
SUMMARY_MAX_CHARS = 400
SOURCE = "vision"
CORRECTION_ID = "correction"
FINDING_PREFIX = "VIS"
SPAN_TEXT_PREFIX = "Visual reading of {label} (page {page}): "
SEVERITY_HEADLINE_CONTRADICTION = 1
SEVERITY_CONTRADICTION = 2
SEVERITY_OTHER = 3

VISION_SYSTEM = """You are a scientific referee who can SEE one page of a paper as an image. The page holds
one figure. Your job: read the figure itself (not the text around it) and check specific claims.
For each item, look at axes (labels, units, scale, ticks), legends, panels, plotted values you can
actually read, error bars, trends and group labels, then decide:
- "Verified": what is drawn matches the claim (give the values you read).
- "Contradicted": what is drawn visibly disagrees with the claim or with the legend/axis
  (e.g. curves inconsistent with the y axis, bars at different heights than reported).
- "Cannot be assessed": the figure does not show it, or the resolution does not allow reading it.
Never guess. Never use knowledge about this paper from outside the image and the text given.
Observations must be concrete and self-contained: panel, axis, the values you read (approximate
values say "about"), and how they compare with the claim.
Return JSON only:
{"figure": "one sentence: what the figure shows (panels, axes)",
 "results": [{"claim_id": "<id>", "status": "Verified" | "Contradicted" | "Cannot be assessed",
              "observation": "...", "panel": "A" | "B" | null}]}"""

CORRECTION_INSTRUCTION = """A CORRECTION NOTICE in the paper folder mentions this figure. Add one result with
"claim_id": "correction": compare the PUBLISHED figure in the image with what the notice says.
"Contradicted" = the published figure indeed shows the problem the notice describes (say what is
wrong, with the values you read). "Verified" = the published figure shows no such problem.
"Cannot be assessed" = you cannot tell from the image."""

_SAFE = re.compile(r"[^A-Za-z0-9]+")


def _png_path(out_dir: Path, file: str, page: int) -> Path:
    stem = _SAFE.sub("_", file.rsplit(".", 1)[0]).strip("_")
    return out_dir / FIGURES_SUBDIR / f"{stem}_p{page}.png"


def render_page(pdf_path: Path, page: int, png_path: Path, dpi: int = RENDER_DPI) -> Path:
    """Render one 1-based page to PNG (pypdfium2, Apache/BSD licensed)."""
    png_path.parent.mkdir(parents=True, exist_ok=True)
    with PDFIUM_LOCK:  # pdfium is not thread-safe
        pdf = pdfium.PdfDocument(str(pdf_path))
        try:
            image = pdf[page - 1].render(scale=dpi / POINTS_PER_INCH).to_pil()
        finally:
            pdf.close()
    image.save(png_path, format="PNG", optimize=True)
    return png_path


def _claim_block(claim: Claim) -> dict[str, Any]:
    return {"claim_id": claim.claim_id, "claim": claim.text, "as_stated": claim.quote,
            "reported_values": [{"name": v.name, "value": v.value, "unit": v.unit,
                                 "ci": [v.ci_low, v.ci_high] if v.ci_low is not None else None}
                                for v in claim.reported_values]}


def build_prompt(group: FigureGroup) -> str:
    fig = group.figure
    parts = [f"FIGURE: {fig.label} of {fig.file}, page {fig.page} (shown in the image).",
             f"LEGEND (from the text layer): {fig.legend_text}"]
    if group.panels:
        parts.append(f"Panels mentioned: {', '.join(sorted(group.panels))}.")
    if group.claims:
        parts.append("CLAIMS TO CHECK AGAINST THE FIGURE:\n"
                     + json.dumps([_claim_block(c) for c in group.claims], ensure_ascii=False, indent=1))
    if group.corrections:
        parts.append(f"CORRECTION NOTICE TEXT: {group.correction_text}\n{CORRECTION_INSTRUCTION}")
    return "\n\n".join(parts)


def _status(raw: Any) -> Optional[Verdict]:
    for v in Verdict:
        if str(raw).strip().lower() == v.value.lower():
            return v
    return None


def parse_results(raw: Any, group: FigureGroup) -> tuple[str, list[dict[str, Any]]]:
    """Keep only well-formed results for claims of this group. Invalid -> ("", [])."""
    if isinstance(raw, list):
        raw = {"results": raw}
    if not isinstance(raw, dict) or not isinstance(raw.get("results"), list):
        return "", []
    allowed = {c.claim_id for c in group.claims} | ({CORRECTION_ID} if group.corrections else set())
    results, seen = [], set()
    for item in raw["results"]:
        if not isinstance(item, dict):
            continue
        cid, status = str(item.get("claim_id", "")).strip(), _status(item.get("status"))
        observation = " ".join(str(item.get("observation") or "").split())
        if cid not in allowed or cid in seen or status is None or len(observation) < MIN_OBSERVATION_CHARS:
            continue
        panel = item.get("panel")
        panel = str(panel).strip().upper()[:3] if panel and str(panel).strip().lower() != "null" else None
        seen.add(cid)
        results.append({"claim_id": cid, "status": status, "observation": observation, "panel": panel})
    description = " ".join(str(raw.get("figure") or "").split())
    return description, results


def _entry(r: dict[str, Any]) -> str:
    who = "Correction notice check" if r["claim_id"] == CORRECTION_ID else f"Claim {r['claim_id']}"
    panel = f", panel {r['panel']}" if r["panel"] else ""
    return f"[{who}{panel}; {r['status'].value}] {r['observation']}"


def _figure_span(group: FigureGroup, description: str, results: list[dict[str, Any]]) -> Span:
    fig = group.figure
    head = SPAN_TEXT_PREFIX.format(label=fig.label, page=fig.page)
    body = " ".join(([description] if description else []) + [_entry(r) for r in results])
    return Span(id=f"{fig.file}#p{fig.page}:FIG{fig.number}", kind=SpanKind.PAGE_IMAGE, file=fig.file,
                page=fig.page, label=fig.label, text=head + body)


def _findings(group: FigureGroup, span: Span, results: list[dict[str, Any]], png_rel: str) -> list[Finding]:
    fig = group.figure
    claims = {c.claim_id: c for c in group.claims}
    legend = Citation(span_id=fig.legend_span_id, quote=fig.legend_quote)
    tag = re.sub(r"[^A-Za-z0-9]+", "", fig.file.rsplit(".", 1)[0]) if fig.file != MAIN_PDF else ""
    findings = []
    for r in results:
        obs = r["observation"]
        cites = [Citation(span_id=span.id, quote=obs[:QUOTE_MAX_CHARS]), legend]
        panel = f" panel {r['panel']}" if r["panel"] else ""
        if r["claim_id"] == CORRECTION_ID:
            cites += [Citation(span_id=c.span_id, quote=c.quote) for c in group.corrections]
            # A correction is about the published figure, not about the claims that cite it:
            # keep it as a documented problem instead of letting it pull those verdicts down.
            claim_ids = []
            summary = f"Published {fig.label}{panel} compared with the correction notice: {obs}"
            expected = group.corrections[0].quote
            severity = SEVERITY_CONTRADICTION if r["status"] == Verdict.CONTRADICTED else SEVERITY_OTHER
        else:
            claim = claims[r["claim_id"]]
            claim_ids = [claim.claim_id]
            summary = f"Visual reading of {fig.label}{panel}: {obs}"
            expected = claim.quote or claim.text
            severity = (SEVERITY_OTHER if r["status"] != Verdict.CONTRADICTED else
                        SEVERITY_HEADLINE_CONTRADICTION if claim.importance == 1 else SEVERITY_CONTRADICTION)
        findings.append(Finding(
            finding_id=f"{FINDING_PREFIX}-{tag}F{fig.number}-{r['claim_id']}", source=SOURCE,
            claim_ids=claim_ids, status=r["status"], summary=summary[:SUMMARY_MAX_CHARS],
            expected=expected, observed=obs, citations=cites, artifact=png_rel, severity=severity))
    return findings


def _ask(group: FigureGroup, png: Path, llm: LLMProtocol) -> Any:
    try:
        return llm.complete_json(VISION_SYSTEM, build_prompt(group), tier=TIER_STRONG,
                                 images=[png], max_tokens=MAX_TOKENS)
    except Exception as exc:  # one figure must not sink the others
        logger.warning("Visual reading of %s p%d failed: %s", group.figure.label, group.figure.page, exc)
        return None


def check_figures(store: EvidenceStore, claims: list[Claim], paper_dir: Path, out_dir: Path,
                  llm: LLMProtocol) -> list[Finding]:
    """Read the most relevant figures visually. Never raises: problems are logged and skipped."""
    out_dir = Path(out_dir)
    try:
        groups = select(build_groups(store, claims))
    except Exception:
        logger.exception("Could not locate figures")
        return []
    if not groups:
        logger.info("No figure linked to a claim or a correction notice: visual reading skipped")
        return []

    rendered: dict[tuple[str, int], Path] = {}
    jobs: list[tuple[FigureGroup, Path]] = []
    for g in groups:  # pdfium is not thread-safe: render sequentially
        key = (g.figure.file, g.figure.page)
        try:
            if key not in rendered:
                rendered[key] = render_page(Path(paper_dir) / g.figure.file, g.figure.page,
                                            _png_path(Path(out_dir), *key))
            jobs.append((g, rendered[key]))
        except Exception as exc:
            logger.warning("Could not render %s page %d: %s", g.figure.file, g.figure.page, exc)
    if not jobs:
        return []

    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_CALLS) as pool:
        answers = list(pool.map(lambda job: _ask(job[0], job[1], llm), jobs))

    findings: list[Finding] = []
    for (group, png), raw in zip(jobs, answers, strict=True):
        description, results = parse_results(raw, group)
        if not results:
            logger.warning("No usable visual reading for %s (page %d)", group.figure.label, group.figure.page)
            continue
        span = _figure_span(group, description, results)
        put_spans(store, [span])
        png_rel = png.relative_to(out_dir).as_posix() if png.is_relative_to(out_dir) else str(png)
        findings += _findings(group, span, results, png_rel)
    logger.info("Visual reading: %d figure(s), %d finding(s)", len(jobs), len(findings))
    return findings
