"""
Shared data contract for every module of the auditor.

Every stage reads and writes these objects. Modules must not invent their own
schemas: if a field is missing, add it here (optional, with a default) so the
other stages keep working.

@author Cristian Encarnacion
"""
from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

from auditor.constants import MAIN_PDF


# --------------------------------------------------------------------------- #
# 1. Evidence: every citable unit of the paper folder                          #
# --------------------------------------------------------------------------- #
class SpanKind(str, Enum):
    TEXT = "text"                # line range of a PDF page
    TABLE = "table"              # table extracted from a PDF page
    FIGURE_CAPTION = "figure_caption"
    PAGE_IMAGE = "page_image"    # rendered page for vision models (low-text pages)
    DATA_CELL = "data_cell"      # cell / row range in csv, xlsx, xls, rda, tsv
    DATA_TABLE = "data_table"    # whole sheet / data frame summary
    CODE = "code"                # line range of a code file
    README = "readme"            # line range of the folder README.md
    COMPUTED = "computed"        # output produced by our own reproduction script


class Span(BaseModel):
    """One citable piece of evidence. `id` is stable and human readable.

    Id formats (the only accepted ones):
      paper.pdf#p3:L12-L15                  text lines 12..15 on page 3
      supplements/correction.pdf#p1:L1-L9    same, for any pdf in the folder
      paper.pdf#p5:T2                       2nd table detected on page 5
      paper.pdf#p4:CAP1                     1st figure caption on page 4
      paper.pdf#p4:FIG1                     what the vision model read from figure 1 on page 4
      data/table_3.csv#R4                   data row 4 (1-based, header = R0)
      data/table_3.csv#R4:c_statistic       single cell (row + column name)
      data/supp.xlsx#Sheet1!B12             excel cell
      data/supp.xlsx#Sheet1!A1:F40          excel range
      data/ParsonsGBM08.rda#GeneAlterGBM    R object
      code/analysis.R#L40-L52               code lines
      README.md#L3-L5                       folder readme lines
      repro/claim_03.py#OUT                 output of our reproduction script
    """

    id: str
    kind: SpanKind
    file: str                         # path relative to the paper folder
    page: Optional[int] = None        # 1-based, pdfs only
    section: Optional[str] = None     # best-effort heading ("Results", "Methods"...)
    label: Optional[str] = None       # "Table 2", "Figure 1B", "Sheet S4"... if known
    line_start: Optional[int] = None
    line_end: Optional[int] = None
    text: str                         # exact text of the span (verbatim, no rewriting)


class EvidenceStore(BaseModel):
    paper_id: str                     # folder name, e.g. "01_Meigs_2008_Type_2_Diabetes"
    main_document: str = MAIN_PDF     # the paper itself (largest top-level PDF when paper.pdf is absent)
    title: Optional[str] = None
    doi: Optional[str] = None
    spans: list[Span] = Field(default_factory=list)
    files_seen: list[str] = Field(default_factory=list)
    files_unreadable: list[str] = Field(default_factory=list)   # with reason in notes
    files_skipped: list[str] = Field(default_factory=list)      # "path: why it was not analysed"
    notes: list[str] = Field(default_factory=list)

    def get(self, span_id: str) -> Optional[Span]:
        for span in self.spans:
            if span.id == span_id:
                return span
        return None


# --------------------------------------------------------------------------- #
# 2. Claims                                                                    #
# --------------------------------------------------------------------------- #
class ClaimType(str, Enum):
    QUANTITATIVE = "quantitative"     # carries numbers that can be recomputed
    ASSOCIATION = "association"       # X is associated with Y
    CAUSAL = "causal"
    METHODOLOGICAL = "methodological"
    DESCRIPTIVE = "descriptive"


class ReportedValue(BaseModel):
    name: str                          # "c-statistic with score", "sensitivity"
    value: float
    unit: Optional[str] = None         # "%", "OR", "HR", "count"...
    ci_low: Optional[float] = None
    ci_high: Optional[float] = None
    p_value: Optional[str] = None      # keep as text: "<0.001", "0.01"
    n: Optional[int] = None
    span_id: str                       # where this number is reported


class Claim(BaseModel):
    claim_id: str                      # "C1", "C2"...
    text: str                          # paraphrase of the claim
    quote: str                         # verbatim supporting sentence from the paper
    type: ClaimType
    importance: int = 2                # 1 = headline claim, 3 = minor
    reported_values: list[ReportedValue] = Field(default_factory=list)
    span_ids: list[str] = Field(default_factory=list)   # where the claim is made


# --------------------------------------------------------------------------- #
# 3. Findings: output of deterministic checks and reproductions               #
# --------------------------------------------------------------------------- #
class Verdict(str, Enum):
    VERIFIED = "Verified"
    CONTRADICTED = "Contradicted"
    CANNOT_BE_ASSESSED = "Cannot be assessed"


class Citation(BaseModel):
    span_id: str
    quote: str                         # verbatim substring of Span.text (checked by citation guard)


class Finding(BaseModel):
    finding_id: str
    source: str                        # "check:statcheck", "check:percent", "repro", "llm"
    claim_ids: list[str] = Field(default_factory=list)
    status: Verdict
    summary: str                       # one or two sentences, plain language
    expected: Optional[str] = None     # what the paper reports
    observed: Optional[str] = None     # what we recomputed
    citations: list[Citation] = Field(default_factory=list)
    artifact: Optional[str] = None     # e.g. "repro/claim_03.py"
    severity: int = 2                  # 1 = changes a conclusion, 3 = cosmetic
    approximate: bool = False          # a re-analysis whose own script says it only approximates the paper's method


class ReproAttempt(BaseModel):
    claim_id: str
    script_path: str                   # relative to the output folder
    ran: bool
    exit_code: Optional[int] = None
    stdout_tail: str = ""
    error: Optional[str] = None
    reported: dict[str, float] = Field(default_factory=dict)
    recomputed: dict[str, float] = Field(default_factory=dict)
    within_tolerance: Optional[bool] = None
    seconds: float = 0.0


# --------------------------------------------------------------------------- #
# 4. Dossier                                                                   #
# --------------------------------------------------------------------------- #
class ClaimAssessment(BaseModel):
    claim_id: str
    verdict: Verdict
    rationale: str
    citations: list[Citation] = Field(default_factory=list)
    finding_ids: list[str] = Field(default_factory=list)
    confidence: float = 0.5            # 0..1


class GapKind(str, Enum):
    PROBLEM = "documented_problem"     # something is wrong (error, inconsistency)
    MISSING = "missing_information"    # something needed is not reported / not provided


class ReportingGap(BaseModel):
    kind: GapKind
    text: str
    citations: list[Citation] = Field(default_factory=list)


class Recommendation(str, Enum):
    ACCEPT = "Accept"
    MINOR = "Minor revision"
    MAJOR = "Major revision"
    REJECT = "Reject"


class RunStats(BaseModel):
    seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0         # part of input_tokens served from the prompt cache
    cost_usd: float = 0.0
    models: list[str] = Field(default_factory=list)
    stage_seconds: dict[str, float] = Field(default_factory=dict)   # wall-clock time per pipeline stage
    stage_cost_usd: dict[str, float] = Field(default_factory=dict)  # model cost per top-level stage


class CitedResource(BaseModel):
    """A dataset, code repository or supplementary file that the paper (or its folder notes) cites."""
    name: str                          # "github.com/owner/repo", "Zenodo record 123", "GEO GSE1234"
    kind: str                          # "code repository" | "data archive" | "accession" | "file"
    url: str
    citation: Citation                 # where the paper folder cites it
    obtained: bool = False
    detail: str = ""                   # what was downloaded, or why it was not
    files: list[str] = Field(default_factory=list)   # evidence files added, relative to the output folder
    bytes: int = 0


class Dossier(BaseModel):
    paper_id: str
    title: Optional[str] = None
    summary: str                                       # <= 150 words
    claims: list[Claim]
    assessments: list[ClaimAssessment]
    data_code_check: list[Finding] = Field(default_factory=list)
    repro_attempts: list[ReproAttempt] = Field(default_factory=list)
    not_run: list[str] = Field(default_factory=list)   # what could not be run and why
    resources: list[CitedResource] = Field(default_factory=list)   # cited data and code, obtained or not
    gaps: list[ReportingGap] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    recommendation: Recommendation
    recommendation_confidence: str                     # "low" | "medium" | "high"
    recommendation_rationale: str
    citations_removed: int = 0                         # dropped by the citation guard
    stats: RunStats = Field(default_factory=RunStats)


class CollectionSummary(BaseModel):
    paper_ids: list[str]
    conflicting_findings: list[str] = Field(default_factory=list)
    shared_data: list[str] = Field(default_factory=list)
    further_evidence_needed: list[str] = Field(default_factory=list)
    stats: RunStats = Field(default_factory=RunStats)
