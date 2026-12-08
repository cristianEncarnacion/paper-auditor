"""
Self-contained HTML viewer for one dossier.

Layout: a sticky rail (paper, decision, verdict ledger, run facts, contents) and a reading column
with the eight required sections. Verdicts are drawn as margin marks; quoted evidence is shown
with a highlighter stroke and opens a drawer with the full source passage, the quote highlighted
and a link to the source file (`paper.pdf#page=N`). No external resources: fonts, CSS and JS are
inline, so the file works offline and prints cleanly.

@author Cristian Encarnacion
"""
from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Optional

from auditor.models import Citation, Dossier, Finding, GapKind, Verdict
from auditor.report.assets import CSS, JS, font_css
from auditor.report.common import (
    ALLOWED_VERDICTS,
    SECTION_ANCHORS,
    SECTION_TITLES,
    VERDICT_CSS,
    CitationIndex,
    assessment_by_claim,
    content_security_policy,
    counter_text,
    fmt_seconds,
    fmt_usd,
    integrity_text,
    safe_href,
    stage_text,
    truncate_summary,
    verdict_counts,
)

GAP_HEADINGS = {GapKind.PROBLEM: "Documented problems", GapKind.MISSING: "Missing information"}
YES_NO = {True: "yes", False: "no", None: "unknown"}
EMPTY = '<p class="empty">None.</p>'
COUNT_UNIT = "count"   # a unit that adds nothing next to an integer
GENERATOR = "Paper Auditor"
COLLECTION_HREF = "../collection_summary.html"   # written next to the paper folders by the CLI
BACK_ICON = ('<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" focusable="false" fill="none" '
             'stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
             '<path d="M15 5l-7 7 7 7"/></svg>')
LINK_ATTRS = 'target="_blank" rel="noopener noreferrer"'
SVG = ('<svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true" focusable="false" fill="none" '
       'stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">{}</svg>')
MARKS = {
    "v-ok": SVG.format('<path d="M4 12.5l5 5L20 6"/>'),
    "v-bad": SVG.format('<path d="M6 6l12 12M18 6L6 18"/>'),
    "v-na": SVG.format('<path d="M9 9a3 3 0 1 1 4.5 2.6c-1 .6-1.5 1.3-1.5 2.4"/><path d="M12 18h.01"/>'),
}
SOURCE_NAMES = {
    "repro": "Re-analysis of the supplied data",
    "vision": "Visual reading of the figure",
    "llm": "Reviewer note",
}
CHECK_NAMES = {
    "statcheck": "p-value recomputed from the test statistic", "ci": "confidence interval and p-value",
    "groupdiff": "group difference recomputed", "binomial_se": "standard error recomputed",
    "percent": "percentage recomputed from counts", "grim": "GRIM test on a mean",
    "grimmer": "GRIMMER test on a standard deviation", "totals": "table totals added up",
    "text_data": "text compared with the data file", "corrections": "correction notice",
}


def e(text: object) -> str:
    return escape(" ".join(str(text if text is not None else "").split()), quote=True)


def badge(verdict: str) -> str:
    return f'<span class="badge {VERDICT_CSS[verdict]}">{e(verdict)}</span>'


def source_name(source: str) -> str:
    if source.startswith("check:"):
        return "Statistical check: " + CHECK_NAMES.get(source.split(":", 1)[1], source.split(":", 1)[1])
    return SOURCE_NAMES.get(source, source)


def cite_html(index: CitationIndex, citation: Citation) -> str:
    i = index.add(citation)
    view = index.views[i]
    cls = "cite" if view.span_found else "cite missing"
    return (f'<q class="quote">{e(view.quote)}</q> '
            f'<button type="button" class="{cls}" data-cite="{i}" aria-haspopup="dialog" '
            f'aria-label="Show the source passage: {e(view.label.strip("[]"))}">{e(view.label)}</button>')


def cites_html(index: CitationIndex, citations: list[Citation]) -> str:
    if not citations:
        return ""
    return '<ul class="cites">' + "".join(f"<li>{cite_html(index, c)}</li>" for c in citations) + "</ul>"


def _section(n: int, body: str, count: str = "") -> str:
    extra = f'<span class="count">{e(count)}</span>' if count else ""
    return (f'<section id="{SECTION_ANCHORS[n]}" aria-labelledby="h-{SECTION_ANCHORS[n]}">'
            f'<h2 id="h-{SECTION_ANCHORS[n]}"><span class="num">{n + 1}.</span>'
            f'{e(SECTION_TITLES[n])}{extra}</h2>{body}</section>')


def _filters() -> str:
    buttons = ['<button type="button" class="on" aria-pressed="true" data-filter="all">All</button>']
    buttons += [f'<button type="button" aria-pressed="false" data-filter="{e(v)}">{e(v)}</button>'
                for v in ALLOWED_VERDICTS]
    return ('<div class="filters" role="group" aria-label="Filter claims by verdict">' + "".join(buttons) + "</div>"
            '<p class="sr-only" role="status" id="filter-status"></p>')


def _unit(unit: Optional[str]) -> str:
    return f" {e(unit)}" if unit and unit != COUNT_UNIT else ""


def _num(value: float) -> str:
    """41.0 -> '41'; 0.534 -> '0.534'."""
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _values_table(claim) -> str:
    if not claim.reported_values:
        return ""
    rows = "".join(
        f"<tr><td>{e(v.name)}</td><td>{e(_num(v.value))}{_unit(v.unit)}</td>"
        f"<td>{e(f'{v.ci_low} to {v.ci_high}') if v.ci_low is not None and v.ci_high is not None else '—'}</td>"
        f"<td>{e(v.p_value or '—')}</td><td>{e(v.n if v.n is not None else '—')}</td></tr>"
        for v in claim.reported_values)
    return ('<div class="tablewrap"><table><thead><tr><th scope="col">Reported value</th><th scope="col">Value</th>'
            '<th scope="col">95% CI</th><th scope="col">p</th><th scope="col">n</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>')


def _claims(d: Dossier, index: CitationIndex) -> str:
    by_claim = assessment_by_claim(d)
    items = []
    for claim in d.claims:
        verdict = by_claim[claim.claim_id][0]
        quote = (cites_html(index, [Citation(span_id=claim.span_ids[0], quote=claim.quote)])
                 if claim.span_ids and claim.quote else "")
        items.append(f'<li data-verdict="{e(verdict)}"><span class="cid">{e(claim.claim_id)}</span>'
                     f'<div>{e(claim.text)}</div>'
                     f'<div class="meta">{badge(verdict)} &nbsp;{e(claim.type.value.capitalize())} claim, '
                     f'importance {claim.importance} of 3</div>'
                     f'<div class="stated">{quote}</div>{_values_table(claim)}</li>')
    return f'<ol class="claims">{"".join(items)}</ol>' if items else EMPTY


def _confidence(value: float) -> str:
    pct = max(0, min(100, round(value * 100)))
    return f'<span class="conf" title="Confidence {pct}%"><i><b style="width:{pct}%"></b></i>{pct}% confidence</span>'


def _evidence(d: Dossier, index: CitationIndex) -> str:
    by_claim = assessment_by_claim(d)
    entries = []
    for claim in d.claims:
        verdict, rationale, confidence, citations, finding_ids = by_claim[claim.claim_id]
        css = VERDICT_CSS[verdict]
        links = ", ".join('<a href="#{0}">{0}</a>'.format(e(x)) for x in finding_ids)
        related = f'<div class="related">Automated checks used: {links}</div>' if finding_ids else ""
        no_cite = "" if citations else '<div class="related">No verifiable supporting passage.</div>'
        entries.append(f'<article class="entry {css}" data-verdict="{e(verdict)}">'
                       f'<div class="mark" aria-hidden="true">{MARKS[css]}</div><div>'
                       f'<div class="head"><span class="cid">{e(claim.claim_id)}</span>{badge(verdict)}'
                       f'{_confidence(confidence)}</div>'
                       f'<div class="claim">{e(claim.text)}</div><p class="rationale">{e(rationale)}</p>'
                       f'{related}{no_cite}{cites_html(index, citations)}</div></article>')
    return (_filters() + "".join(entries)) if entries else EMPTY


def _readable(value: object) -> str:
    """Re-analysis output is JSON; show its notes rather than raw JSON."""
    text = str(value or "")
    if text.lstrip().startswith("{"):
        try:
            data = json.loads(text)
            rec = data.get("recomputed") or {}
            parts = [f"{k} = {v}" for k, v in rec.items()]
            if data.get("notes"):
                parts.append(str(data["notes"]))
            return "; ".join(parts) or "—"
        except (ValueError, AttributeError):
            return text
    return text


def _finding(f: Finding, index: CitationIndex) -> str:
    css = VERDICT_CSS[f.status.value]
    compare = ""
    if f.expected or f.observed:
        compare = (f'<dl class="compare"><dt>Paper</dt><dd>{e(_readable(f.expected) or "—")}</dd>'
                   f'<dt>Recomputed</dt><dd>{e(_readable(f.observed) or "—")}</dd></dl>')
    kind = "Rendered page" if (f.artifact or "").lower().endswith(".png") else "Script"
    link = safe_href(f.artifact)
    artifact = (f'<div class="artifact">{kind}: <a href="{e(link)}" {LINK_ATTRS}>{e(link)}</a></div>' if link else "")
    claims = f'<span>Claims {e(", ".join(f.claim_ids))}</span>' if f.claim_ids else ""
    return (f'<div class="finding {css}" id="{e(f.finding_id)}"><div class="mark" aria-hidden="true">{MARKS[css]}</div>'
            f'<div><div class="src"><b>{e(f.finding_id)}</b>{badge(f.status.value)}'
            f'<span>{e(source_name(f.source))}</span>'
            f'{claims}</div><p>{e(f.summary)}</p>{compare}{artifact}{cites_html(index, f.citations)}</div></div>')


def _resources(d: Dossier, index: CitationIndex) -> str:
    """Data and code the paper cites: what was downloaded and added to the evidence, and what was not."""
    if not d.resources:
        return ""
    items = []
    for r in d.resources:
        state = "obtained" if r.obtained else "not obtained"
        # the address is printed, not linked: the page stays self-contained and opens nothing by itself
        items.append(f'<li><b>{e(r.name)}</b> <span class="muted">({e(r.kind)}, {e(r.url)})</span> · {state} · '
                     f"{e(r.detail)}{cites_html(index, [r.citation])}</li>")
    return '<h3>Data and code cited by the paper</h3><ul class="notrun">' + "".join(items) + "</ul>"


def _data_code(d: Dossier, index: CitationIndex, out_dir: Path) -> str:
    parts = []
    order = [Verdict.CONTRADICTED, Verdict.CANNOT_BE_ASSESSED, Verdict.VERIFIED]
    for status in order:
        group = [f for f in d.data_code_check if f.status == status]
        if group:
            parts.append(f"<h3>{e(status.value)} ({len(group)})</h3>")
            parts += [_finding(f, index) for f in group]
    if not d.data_code_check:
        parts.append('<p class="empty">No automated checks produced findings.</p>')
    parts.append(_resources(d, index))
    parts.append("<h3>Re-analysis scripts</h3>")
    if d.repro_attempts:
        rows = []
        for a in d.repro_attempts:
            path = safe_href(a.script_path)
            log = Path(path).with_suffix(".log").as_posix() if path else ""
            log_link = f' (<a href="{e(log)}" {LINK_ATTRS}>log</a>)' if log and (out_dir / log).exists() else ""
            values = "<br>".join(f"{e(k)}: {e(v)} → {e(a.recomputed.get(k, '—'))}" for k, v in a.reported.items())
            err = f'<div class="muted">{e(a.error)}</div>' if a.error else ""
            script = (f'<a href="{e(path)}" {LINK_ATTRS}>{e(Path(path).name)}</a>' if path
                      else '<span class="muted">no script (not reproducible)</span>')
            rows.append(f'<tr><td>{e(a.claim_id)}</td><td>{script}{log_link}</td><td>{YES_NO[a.ran]}</td>'
                        f'<td>{YES_NO[a.within_tolerance]}</td><td>{values or "—"}{err}</td>'
                        f'<td>{fmt_seconds(a.seconds)}</td></tr>')
        parts.append('<div class="tablewrap"><table><thead><tr><th scope="col">Claim</th><th scope="col">Script</th>'
                     '<th scope="col">Ran</th><th scope="col">Matches the paper</th>'
                     '<th scope="col">Paper → recomputed</th><th scope="col">Time</th></tr></thead>'
                     f"<tbody>{''.join(rows)}</tbody></table></div>")
    else:
        parts.append(EMPTY)
    parts.append("<h3>Not run</h3>")
    parts.append('<ul class="notrun">' + "".join(f"<li>{e(x)}</li>" for x in d.not_run) + "</ul>"
                 if d.not_run else EMPTY)
    return "".join(parts)


def _gaps(d: Dossier, index: CitationIndex) -> str:
    cols = []
    for kind, heading in GAP_HEADINGS.items():
        gaps = [g for g in d.gaps if g.kind == kind]
        body = ("<ul>" + "".join(f"<li>{e(g.text)}{cites_html(index, g.citations)}</li>" for g in gaps)
                + "</ul>") if gaps else EMPTY
        cols.append(f"<div><h3>{e(heading)}</h3>{body}</div>")
    return f'<div class="gaps">{"".join(cols)}</div>'


def _recommendation(d: Dossier) -> str:
    key = d.recommendation.value.split()[0]
    return (f'<div class="rec"><span class="badge r-{e(key)}">{e(d.recommendation.value)}</span>'
            f'<span class="muted">{e(d.recommendation_confidence.capitalize())} confidence</span></div>'
            f"<p>{e(d.recommendation_rationale)}</p>")


def _run(d: Dossier, index: CitationIndex) -> str:
    st = d.stats
    rows = [("Time", fmt_seconds(st.seconds)),
            ("Time and cost by stage", stage_text(st.stage_seconds, st.stage_cost_usd)),
            ("Cost (USD)", fmt_usd(st.cost_usd)),
            ("Input tokens", f"{st.input_tokens:,}"),
            ("Of which read from the prompt cache", f"{st.cache_read_tokens:,}"),
            ("Output tokens", f"{st.output_tokens:,}"), ("Models", ", ".join(st.models) or "—"),
            ("Citations removed by the citation guard", str(d.citations_removed)),
            ("Citation integrity", integrity_text(index.verified_count, len(index.views)))]
    return ('<div class="tablewrap"><table><tbody>' +
            "".join(f'<tr><th scope="row">{e(k)}</th><td>{e(v)}</td></tr>' for k, v in rows) + "</tbody></table></div>")


def _ledger(d: Dossier) -> str:
    counts = verdict_counts(d)
    total = sum(counts.values()) or 1
    bar = "".join(f'<span class="{VERDICT_CSS[v]}" style="width:{100 * counts.get(v, 0) / total:.2f}%"></span>'
                  for v in ALLOWED_VERDICTS)
    rows = "".join(f'<li class="{VERDICT_CSS[v]}"><b>{counts.get(v, 0)}</b> {e(v)}</li>' for v in ALLOWED_VERDICTS)
    return (f'<div class="ledger"><div class="total">{len(d.claims)} claims checked</div>'
            f'<div class="bar" aria-hidden="true"><div class="fill">{bar}</div></div>'
            f'<ul class="tally">{rows}</ul><div class="sr-only">{e(counter_text(d))}</div></div>')


def _json_for_script(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")


def render_html(d: Dossier, index: CitationIndex, out_dir: Path,
                collection_href: Optional[str] = COLLECTION_HREF) -> str:
    back = (f'<a class="back" href="{e(safe_href(collection_href))}">{BACK_ICON}All papers</a>'
            if safe_href(collection_href) else "")
    sections = [
        _section(0, f'<div class="summary"><p>{e(truncate_summary(d.summary)) or "None."}</p></div>'),
        _section(1, _claims(d, index), f"{len(d.claims)}"),
        _section(2, _evidence(d, index)),
        _section(3, _data_code(d, index, out_dir), f"{len(d.data_code_check)} findings"),
        _section(4, _gaps(d, index), f"{len(d.gaps)}"),
        _section(5, '<ol class="questions">' + "".join(f"<li>{e(q)}</li>" for q in d.questions) + "</ol>"
                 if d.questions else EMPTY, f"{len(d.questions)}"),
        _section(6, _recommendation(d)),
    ]
    sections.append(_section(7, _run(d, index)))  # last: integrity covers every citation above
    total, verified = len(index.views), index.verified_count
    integrity_cls = "integrity" + ("" if total and verified == total else " warn")
    nav = "".join(f'<li><a href="#{a}"><span>{i + 1}</span>{e(t)}</a></li>'
                  for i, (a, t) in enumerate(zip(SECTION_ANCHORS, SECTION_TITLES, strict=True)))
    data = [{"id": v.span_id, "label": v.label, "quote": v.quote, "href": safe_href(v.href), "page": v.page,
             "kind": v.kind, "found": v.span_found, "before": v.before, "match": v.match, "after": v.after}
            for v in index.views]
    title = d.title or d.paper_id
    key = d.recommendation.value.split()[0]
    csp = content_security_policy(JS)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="referrer" content="no-referrer">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="generator" content="{GENERATOR}">
<title>Review of {e(title)}</title>
<style>{font_css()}{CSS}</style></head>
<body><a class="skip" href="#summary">Skip to the review</a>
<div class="shell">
<header class="rail">
{back}<div class="pid">{e(d.paper_id)}</div>
<h1 title="{e(title)}">{e(title)}</h1>
<div class="decision r-{e(key)}"><div class="what">{e(d.recommendation.value)}</div>
<div class="why">Recommendation, {e(d.recommendation_confidence)} confidence</div></div>
{_ledger(d)}
<div class="facts"><p class="{integrity_cls}">{e(integrity_text(verified, total))}</p>
<p>Reviewed in {e(fmt_seconds(d.stats.seconds))} for {e(fmt_usd(d.stats.cost_usd))}</p></div>
<nav class="toc" aria-label="Sections"><ol>{nav}</ol></nav>
</header>
<main class="read">{''.join(sections)}
<footer>Generated by {GENERATOR}. Select any source line to read the passage it quotes.</footer></main>
</div>
<div id="scrim"></div>
<div id="panel" role="dialog" aria-modal="true" aria-labelledby="panel-title" inert><div class="ph">
<h2 id="panel-title"></h2><button type="button">Close</button></div><div class="pm"></div>
<div class="pb" tabindex="0" role="region" aria-label="Source passage"></div></div>
<script type="application/json" id="cite-data">{_json_for_script(data)}</script>
<script>{JS}</script>
</body></html>
"""
