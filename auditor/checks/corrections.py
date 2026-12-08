"""
Corrections: a correction / erratum / corrigendum inside the paper folder is valid evidence.

For every sentence of a correction notice that names a table or figure, a Finding links it to
the claims that rely on that table/figure. When the notice says a value "should read X", the
paper text is searched for X: if the PDF already prints the corrected value, that is reported.
Quoted labels in the notice ('early.pathology.mean') are located in the data files.

Status is always "Cannot be assessed" here: a notice documents a problem but does not, by itself,
refute or support a specific claim (the judge weighs it; a check "Verified" would count as hard
support in the verdict rules). Severity 2 when it touches a claim's evidence.

@author Cristian Encarnacion
"""
from __future__ import annotations

import logging
import re
import string
from typing import Optional

from auditor.checks.base import cite, data_spans, make_finding, text_spans
from auditor.checks.constants import FIGURE_REF, NUM, SEVERITY_MAJOR, SEVERITY_MINOR, TABLE_REF
from auditor.checks.parse import to_number
from auditor.evidence import correction_files, main_pdf
from auditor.models import Citation, Claim, EvidenceStore, Finding, SpanKind, Verdict

logger = logging.getLogger(__name__)

NAME = "corrections"
SENTENCE = re.compile(r"\S.*?(?:[.;](?=\s+[A-Z(])|\Z)", re.S)   # "4.6" and "late.pathology" do not end it
SHOULD_READ = re.compile(r"should (?:read|be|have been)\s*[‘'\"“]?(" + NUM + r")")
QUOTED_LABEL = re.compile(r"[‘'\"“]([A-Za-z][\w.\- ]{2,60}?)[’'\"”]")
ROW_KEY = re.compile(r"\b(rs\d+|[A-Z][A-Z0-9]{2,})\b")
INVISIBLE = dict.fromkeys((0xFFFE, 0x00AD), None)
SUPPLEMENTARY = "Supplementary "
LEADING_PUNCT = string.whitespace + ".;,"
DATA_TABLE_FILE = re.compile(r"table[_\- ]?0*(\d+)", re.I)


def _refs(text: str) -> set[str]:
    text = text.translate(INVISIBLE)
    refs = set()
    for pattern, kind in ((TABLE_REF, "Table"), (FIGURE_REF, "Figure")):
        for m in pattern.finditer(text):
            prefix = SUPPLEMENTARY if m.group(0).lower().startswith(SUPPLEMENTARY.lower()) else ""
            refs.add(f"{prefix}{kind} {m.group(1).upper()}")
    return refs


def _claims_for(refs: set[str], claims: list[Claim], store: EvidenceStore) -> list[str]:
    linked = []
    for c in claims:
        texts = [c.text, c.quote] + [s.text for sid in c.span_ids if (s := store.get(sid))]
        claim_refs = set().union(*(_refs(t) for t in texts)) if texts else set()
        files = {sid.split("#", 1)[0] for sid in c.span_ids} | {v.span_id.split("#", 1)[0] for v in c.reported_values}
        data_refs = {f"Supplementary Table {int(m.group(1))}" for f in files if (m := DATA_TABLE_FILE.search(f))}
        if refs & (claim_refs | data_refs):
            linked.append(c.claim_id)
    return linked


def _corrected_value_in_paper(store: EvidenceStore, sentence: str, value_text: str) -> Optional[Citation]:
    target = to_number(value_text).value
    paper = main_pdf(store)
    keys = set(ROW_KEY.findall(sentence))
    for span in text_spans(store):
        if span.file != paper:
            continue
        for m in re.finditer(NUM, span.text):
            try:
                if to_number(m.group(0)).value != target:
                    continue
            except ValueError:
                continue
            line_start = span.text.rfind("\n", 0, m.start()) + 1
            line_end = span.text.find("\n", m.end())
            line = span.text[line_start: line_end if line_end >= 0 else len(span.text)]
            if not keys or any(k in line for k in keys):
                return cite(span, line_start, line_end if line_end >= 0 else len(span.text))
    return None


def _labels_in_data(store: EvidenceStore, sentence: str) -> list[Citation]:
    cites = []
    for label in QUOTED_LABEL.findall(sentence):
        for span in data_spans(store):
            pos = span.text.find(label)
            if pos >= 0:
                cites.append(cite(span, pos, pos + len(label)))
                break
    return cites


def check(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    findings: list[Finding] = []
    for name in correction_files(store):
        for span in [s for s in store.spans if s.file == name and s.kind != SpanKind.PAGE_IMAGE]:
            for m in SENTENCE.finditer(span.text):
                sentence = m.group(0)
                refs = _refs(sentence)
                if not sentence.strip() or not refs:
                    continue
                start = m.start() + (len(sentence) - len(sentence.lstrip(LEADING_PUNCT)))
                citations = [cite(span, start, m.end())]
                linked = _claims_for(refs, claims, store)
                observed = None
                should = SHOULD_READ.search(sentence)
                summary = f"The correction notice ({name}) amends {', '.join(sorted(refs))}."
                status = Verdict.CANNOT_BE_ASSESSED
                if should:
                    in_paper = _corrected_value_in_paper(store, sentence, should.group(1))
                    if in_paper:
                        citations.append(in_paper)
                        observed = f"The paper PDF already prints the corrected value {should.group(1)}."
                        summary += " The PDF in the folder already shows the corrected value."
                    else:
                        observed = f"The corrected value {should.group(1)} is not printed in the paper PDF."
                label_cites = _labels_in_data(store, sentence)
                if label_cites:
                    citations += label_cites
                    observed = (observed + " " if observed else "") + \
                        "The labels named by the notice are present in the supplied data files."
                findings.append(make_finding(NAME, status, summary, citations,
                                             expected=" ".join(sentence.split()), observed=observed,
                                             severity=SEVERITY_MAJOR if linked else SEVERITY_MINOR,
                                             claim_ids=linked))
    return findings
