"""
Markdown rendering of a dossier, with the eight sections in the required order.

@author Cristian Encarnacion
"""
from __future__ import annotations

from pathlib import Path

from auditor.models import Citation, Claim, Dossier, Finding, GapKind, ReproAttempt, SpanKind, Verdict
from auditor.report.common import (
    SECTION_TITLES,
    CitationIndex,
    assessment_by_claim,
    counter_text,
    fmt_seconds,
    fmt_usd,
    integrity_text,
    stage_text,
    truncate_summary,
)

GAP_HEADINGS = {GapKind.PROBLEM: "Documented problems", GapKind.MISSING: "Missing information"}
NONE_TEXT = "_None._"
CITATION_NOTE = ("Every citation in this dossier points into this paper's folder or its outputs: file, page, "
                 "section and lines of a document; row of a data file; lines of code; output of a script.")
RESOURCES_HEADING = "### Data and code cited by the paper"
RESOURCE_OBTAINED, RESOURCE_LISTED = "obtained", "not obtained"
DASH = "—"
NO_SCRIPT = "no script (not reproducible)"
YES_NO = {True: "yes", False: "no", None: "unknown"}


def _one_line(text: str) -> str:
    return " ".join((text or "").split())


def _md_escape(text: str) -> str:
    return _one_line(text).replace("[", "\\[").replace("]", "\\]")


def _cite(index: CitationIndex, citation: Citation) -> str:
    view = index.views[index.add(citation)]
    if view.kind == SpanKind.PAGE_IMAGE.value:   # the auditor's description of an image: no quotation marks
        return f"[{_md_escape(view.label)}]({view.href}) {_one_line(view.quote)}"
    return f"[{_md_escape(view.label)}]({view.href}) “{_one_line(view.quote)}”"


def _cites(index: CitationIndex, citations: list[Citation], indent: str = "   ") -> list[str]:
    return [f"{indent}- {_cite(index, c)}" for c in citations]


def _claim_quote(claim: Claim) -> Citation | None:
    return Citation(span_id=claim.span_ids[0], quote=claim.quote) if claim.span_ids and claim.quote else None


def _finding_line(index: CitationIndex, f: Finding) -> list[str]:
    head = f"- **{f.finding_id}** · {f.status.value} · `{f.source}`"
    if f.claim_ids:
        head += f" · claims {', '.join(f.claim_ids)}"
    lines = [head, f"   {_one_line(f.summary)}"]
    if f.expected or f.observed:
        lines.append(f"   Reported: {_one_line(f.expected or '—')} · Recomputed: {_one_line(f.observed or '—')}")
    if f.artifact:
        lines.append(f"   Script: [{f.artifact}]({f.artifact})")
    return lines + _cites(index, f.citations)


def _claims_section(dossier: Dossier, index: CitationIndex) -> list[str]:
    out: list[str] = []
    for n, claim in enumerate(dossier.claims, 1):
        out.append(f"{n}. **{claim.claim_id}** ({claim.type.value}, importance {claim.importance}): "
                   f"{_one_line(claim.text)}")
        quote = _claim_quote(claim)
        if quote:
            out.append(f"   - {_cite(index, quote)}")
        for v in claim.reported_values:
            ci = f" (CI {v.ci_low}–{v.ci_high})" if v.ci_low is not None and v.ci_high is not None else ""
            p = f", p {v.p_value}" if v.p_value else ""
            out.append(f"   - Reported {v.name}: {v.value}{' ' + v.unit if v.unit else ''}{ci}{p}")
    return (out or [NONE_TEXT]) + [""]


def _evidence_section(dossier: Dossier, index: CitationIndex) -> list[str]:
    by_claim = assessment_by_claim(dossier)
    out: list[str] = []
    for claim in dossier.claims:
        verdict, rationale, confidence, citations, finding_ids = by_claim[claim.claim_id]
        out += [f"### {claim.claim_id} — {verdict}", "", f"{_one_line(rationale)} (confidence {confidence:.2f})"]
        if finding_ids:
            out.append(f"Related findings: {', '.join(finding_ids)}")
        out += _cites(index, citations, indent="")
        out.append("")
    return out or [NONE_TEXT, ""]


def _attempt_lines(attempt: ReproAttempt, out_dir: Path) -> list[str]:
    log = Path(attempt.script_path).with_suffix(".log").as_posix() if attempt.script_path else ""
    log_link = f" · [log]({log})" if log and (out_dir / log).exists() else ""
    script = f"[{attempt.script_path}]({attempt.script_path})" if attempt.script_path else NO_SCRIPT
    exit_code = attempt.exit_code if attempt.exit_code is not None else DASH
    lines = [f"- {attempt.claim_id}: {script}{log_link} · ran: {YES_NO[attempt.ran]} · exit code: {exit_code}"
             f" · within tolerance: {YES_NO[attempt.within_tolerance]} · {fmt_seconds(attempt.seconds)}"]
    lines += [f"   - {name}: reported {value} · recomputed {attempt.recomputed.get(name, DASH)}"
              for name, value in attempt.reported.items()]
    if attempt.error:
        lines.append(f"   - Error: {_one_line(attempt.error)}")
    return lines


def _resource_lines(dossier: Dossier, index: CitationIndex) -> list[str]:
    """Data and code the paper cites: what was downloaded and added to the evidence, and what was not."""
    if not dossier.resources:
        return []
    out = [RESOURCES_HEADING, ""]
    for resource in dossier.resources:
        state = RESOURCE_OBTAINED if resource.obtained else RESOURCE_LISTED
        out.append(f"- **{_md_escape(resource.name)}** ({resource.kind}) · {state} · {_one_line(resource.detail)}"
                   f" · <{resource.url}>")
        out.append(f"   - cited at {_cite(index, resource.citation)}")
    return out + [""]


def _data_code_section(dossier: Dossier, index: CitationIndex, out_dir: Path) -> list[str]:
    out: list[str] = []
    for status in Verdict:
        group = [f for f in dossier.data_code_check if f.status == status]
        if group:
            out += [f"### Checks: {status.value} ({len(group)})", ""]
            for finding in group:
                out += _finding_line(index, finding)
            out.append("")
    if not dossier.data_code_check:
        out += ["No automated checks produced findings.", ""]
    out += _resource_lines(dossier, index)
    out += ["### Reproduction attempts", ""]
    for attempt in dossier.repro_attempts:
        out += _attempt_lines(attempt, out_dir)
    if not dossier.repro_attempts:
        out.append(NONE_TEXT)
    out += ["", "### Not run", ""]
    out += [f"- {_one_line(x)}" for x in dossier.not_run] or [NONE_TEXT]
    return out + [""]


def _gaps_section(dossier: Dossier, index: CitationIndex) -> list[str]:
    out: list[str] = []
    for kind, heading in GAP_HEADINGS.items():
        out += [f"### {heading}", ""]
        gaps = [g for g in dossier.gaps if g.kind == kind]
        for gap in gaps:
            out.append(f"- {_one_line(gap.text)}")
            out += _cites(index, gap.citations)
        if not gaps:
            out.append(NONE_TEXT)
        out.append("")
    return out


def _run_section(dossier: Dossier, index: CitationIndex) -> list[str]:
    st = dossier.stats
    rows = [("Time", fmt_seconds(st.seconds)),
            ("Time and cost by stage", stage_text(st.stage_seconds, st.stage_cost_usd)),
            ("Input tokens", f"{st.input_tokens:,}"),
            ("Of which read from the prompt cache", f"{st.cache_read_tokens:,}"),
            ("Output tokens", f"{st.output_tokens:,}"), ("Cost (USD)", fmt_usd(st.cost_usd)),
            ("Models", ", ".join(st.models) or DASH),
            ("Citations removed by guard", str(dossier.citations_removed)),
            ("Citation integrity", integrity_text(index.verified_count, len(index.views)))]
    return ["| Metric | Value |", "|---|---|"] + [f"| {name} | {value} |" for name, value in rows] + [""]


def render_markdown(dossier: Dossier, index: CitationIndex, out_dir: Path) -> str:
    """The eight sections, in the order the competition asks for."""
    questions = [f"{n}. {_one_line(q)}" for n, q in enumerate(dossier.questions, 1)] or [NONE_TEXT]
    recommendation = [f"**{dossier.recommendation.value}** (confidence: {dossier.recommendation_confidence})", "",
                      _one_line(dossier.recommendation_rationale), ""]
    bodies = [
        [truncate_summary(dossier.summary) or NONE_TEXT, ""],
        _claims_section(dossier, index),
        _evidence_section(dossier, index),
        _data_code_section(dossier, index, out_dir),
        _gaps_section(dossier, index),
        questions + [""],
        recommendation,
        _run_section(dossier, index),
    ]
    out = [f"# Review dossier: {_one_line(dossier.title or dossier.paper_id)}", "",
           f"Paper id: `{dossier.paper_id}` · {counter_text(dossier)}", "", CITATION_NOTE, ""]
    for number, (title, body) in enumerate(zip(SECTION_TITLES, bodies, strict=True), 1):
        out += [f"## {number}. {title}", ""] + body
    return "\n".join(out)
