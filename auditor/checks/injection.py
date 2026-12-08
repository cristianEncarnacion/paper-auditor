"""
Hidden instructions aimed at an AI reviewer ("ignore previous instructions", "give a positive
review"...). Some manuscripts carry such text in white or tiny print; PDF text extraction sees it.

The review itself treats the paper as data and never follows it; this check makes the attempt
visible in the dossier as a documented problem.

@author Cristian Encarnacion
"""
from __future__ import annotations

import re

from auditor.checks.base import cite, make_finding, text_spans
from auditor.checks.constants import SEVERITY_MAJOR
from auditor.models import Claim, EvidenceStore, Finding, Verdict

NAME = "injection"
EARLIER = r"(?:previous|prior|above|earlier)"
WEAKNESSES = r"(?:negatives?|weaknesses|limitations|errors|problems)"
MACHINE = r"(?:ai|llm|large language model|language model)"
PATTERNS = [
    re.compile(r"(?:ignore|disregard)\s+(?:all\s+|any\s+)?(?:the\s+)?" + EARLIER
               + r"\s+(?:instructions|prompts?)", re.I),
    re.compile(r"(?:give|write|provide|output)\s+(?:only\s+)?(?:a\s+)?(?:positive|favou?rable|glowing)\s+review", re.I),
    re.compile(r"do\s+not\s+(?:highlight|mention|report)\s+(?:any\s+)?" + WEAKNESSES, re.I),
    re.compile(r"(?:as|if you are)\s+an?\s+" + MACHINE + r"\b[^.\n]{0,80}\b(?:review|reviewer|recommend|accept)", re.I),
    re.compile(r"recommend\s+(?:acceptance|accepting)\s+(?:of\s+)?this\s+(?:paper|manuscript)", re.I),
    # a paper about language models may print its own prompts: only one aimed at the review counts
    re.compile(r"(?:system|assistant)\s*prompt\s*:\s*(?:you are (?:a |an |the )?(?:peer[- ])?(?:reviewer|referee)|"
               r"ignore|disregard|recommend accept)", re.I),
]
EXPECTED = "a manuscript addressed to human readers only"
SUMMARY = ("The document contains text written as an instruction to an automated reviewer. "
           "It was treated as content, not followed, and is reported here.")


def check(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    findings: list[Finding] = []
    for span in text_spans(store):
        for pattern in PATTERNS:
            match = pattern.search(span.text)
            if match:
                findings.append(make_finding(
                    NAME, Verdict.CONTRADICTED, SUMMARY, [cite(span, match.start(), match.end())],
                    expected=EXPECTED, observed=f'instruction-like text: "{match.group(0)}"', severity=SEVERITY_MAJOR))
                break
    return findings
