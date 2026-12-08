"""
Tolerances, thresholds and regular expressions shared by every deterministic check.

Nothing numeric or textual is hardcoded inside the check functions: it lives here.

@author Cristian Encarnacion
"""
from __future__ import annotations

import re

from auditor.models import SpanKind

# --------------------------------------------------------------------------- what to scan
TEXT_KINDS = (SpanKind.TEXT, SpanKind.TABLE, SpanKind.FIGURE_CAPTION)
DATA_KINDS = (SpanKind.DATA_CELL, SpanKind.DATA_TABLE)

# --------------------------------------------------------------------------- statistics
ALPHA = 0.05
Z_CRIT_95 = 1.959963984540054
CI_LEVEL_Z = {90: 1.6448536269514722, 95: Z_CRIT_95, 99: 2.5758293035489004}
DEFAULT_CI_LEVEL = 95

# --------------------------------------------------------------------------- tolerances
# Computed p must fall inside the reported p's rounding interval, widened by this relative slack.
P_RELATIVE_SLACK = 0.0
# CI centre check: allowed gap between the estimate and the CI centre, beyond rounding
# (log units for ratios, fraction of the CI half-width for linear measures).
CI_CENTER_SLACK_LOG = 0.03
CI_CENTER_SLACK_LINEAR = 0.10
# p recomputed from a CI is approximate: accept within this factor of the reported p.
CI_P_FACTOR = 2.0
# Group-difference Z: relative tolerance between reported and recomputed Z (beyond rounding).
Z_RELATIVE_TOLERANCE = 0.15
# Binomial SE of an allele frequency vs the reported "±": relative tolerance beyond rounding.
SE_RELATIVE_TOLERANCE = 0.20
# Percentages: extra slack (percentage points) beyond the reported rounding.
PERCENT_SLACK_PP = 0.05

# --------------------------------------------------------------------------- GRIM / GRIMMER
GRIM_MAX_N = 200

# --------------------------------------------------------------------------- severities
SEVERITY_CONCLUSION = 1      # changes a conclusion (e.g. significance flips)
SEVERITY_MAJOR = 2           # numbers do not add up
SEVERITY_MINOR = 3           # cosmetic / rounding / typo

# --------------------------------------------------------------------------- text windows
LINK_CHARS = 80              # max distance between a statistic and its p value
LOOKBACK_CHARS = 140         # context searched before a number (measure type, n)
MIN_QUOTE_CHARS = 12
MAX_QUOTE_CHARS = 300

# --------------------------------------------------------------------------- regex pieces
# A number as printed in papers: thousands separators, Lancet middle dot, unicode minus,
# scientific notation "1.2×10−5", "1.2 x 10^-5", "1.2e-5".
_MINUS = "[-−–]"
NUM = (r"(?<![\w.·])" + _MINUS + r"?(?:\d{1,3}(?:,\d{3})+|\d+|(?=[.·]\d))(?:[.·]\d+)?"
       r"(?:\s?[×x]\s?10\s?\^?\s?" + _MINUS + r"?\s?\d+|[eE]" + _MINUS + r"?\d+)?(?![\d])")
DASH_ALT = r"\s*[-–—−]\s*|\s+to\s+"
DASH = "(?:" + DASH_ALT + ")"
APPROX_WORDS = re.compile(r"(?:nearly|about|approximately|approx\.?|almost|around|roughly|over|"
                          r"more than|less than|up to|at least|~|≈|>|<|≥|≤)\s*$", re.I)
# Abbreviations are case-sensitive on purpose: the word "or" must not mean "odds ratio".
RATIO_WORDS = re.compile(r"(?i:odds ratio|hazard ratio|relative risk|risk ratio|rate ratio|fold)|\bOR\b|\bHR\b|"
                         r"\bRR\b|\bIRR\b|\baOR\b|\baHR\b")
LINEAR_WORDS = re.compile(r"c[- ]statistic|\bAUC\b|area under|difference|\bmean\b|\bbeta\b|β|"
                          r"coefficient|slope|change", re.I)
# CI methods that are not symmetric on the log or linear scale: no centre check.
ASYMMETRIC_CI_METHODS = re.compile(r"bootstrap|percentile|exact|profile|likelihood|Bayesian|credible|"
                                   r"Wilson|Clopper|Fieller|mid-?p", re.I)
# Paired / repeated designs: the group SEs alone do not give the Z (covariance missing).
# ("age-matched controls" is a separate group, not a paired design.)
PAIRED_WORDS = re.compile(r"\bpaired\b|\bmatched[- ](?:pairs?|design|samples?|analysis)|within[- ]subjects?|"
                          r"repeated[- ]measures?|before and after|pre[- ]?post|cross-?over", re.I)
# A statistic and a p value must not be separated by a sentence end.
SENTENCE_END = re.compile(r"\.\s+[A-Z]")   # ";" does not end the clause: "(0.16 ± 0.03; Z = 2.44)"
# "(n = 30)" right after a "±" value belongs to that value.
N_AFTER = re.compile(r"\s*[(,;]?\s*n\s*=\s*(\d[\d,]*)", re.I)
MAX_NUMBER = 1e300
MAX_WORD_EXPANSION = 40       # chars a quote may grow to reach a word boundary
# A p value adjusted for multiple comparisons cannot be recomputed from one statistic or one interval.
ADJUSTED_P = re.compile(r"\b(?:adjust(?:ed|ment)|correct(?:ed|ion)\s+(?:p|for multiple)|bonferroni|holm|hochberg|"
                        r"benjamini|fdr|false discovery|q[- ]?values?|family[- ]?wise|multiplicity|permutation)\b",
                        re.I)
# The narrower case of a p corrected for multiplicity ("adjusted odds ratio" is not one): such a p is
# not the p of the interval printed next to it.
MULTIPLICITY_P = re.compile(r"\b(?:bonferroni|holm|hochberg|benjamini|fdr|false discovery|q[- ]?values?|"
                            r"family[- ]?wise|multiplicity|permutation|multiple (?:comparisons?|testing|tests)|"
                            r"(?:adjust|correct)ed p|p[- ]?adj\w*)\b", re.I)
# Claim <-> finding link: numbers below this (and integers) are too common to identify a result.
LINK_MIN_NUMBER_DIGITS = 2
# Significance thresholds and the confidence level appear next to every result: they identify none.
LINK_COMMON_NUMBERS = frozenset({"0.05", "0.01", "0.001", "0.0001", "95"})
LINK_MIN_SHARED_NUMBERS = 2    # numbers a finding and a claim must share (fewer if the finding has fewer)
N_BEFORE = re.compile(r"(?:\bn\s*=\s*(\d[\d,]*)|(?<![\d.,·])(\d[\d,]*)\s+(?:[a-z-]+\s+){0,3}?"
                      r"(?:patients|participants|subjects|controls|cases|people|persons|individuals|"
                      r"families|women|men|children|mice|samples|donors))", re.I)
ALLELE_WORDS = re.compile(r"allele|genotype frequenc|\bAF\b|MAF", re.I)
TOTAL_LABELS = re.compile(r"^\s*(?:total|all|overall|sum)\b", re.I)
TABLE_REF = re.compile(r"\b(?:Supplementary\s+)?Tables?\s+(S?\d{1,2}[A-Za-z]?)\b")
FIGURE_REF = re.compile(r"\b(?:Supplementary\s+)?Fig(?:ure)?s?\.?\s*(S?\d{1,2})"
                        r"(?:([A-Ha-h])\b|,?\s+[Pp]anels?\s+([A-H])\b)?")
# OCR of old scans turns "±" into " t " ("0.50 t 0.06"): accepted only between two decimals.
OCR_PLUS_MINUS = r"\s+t\s+"
