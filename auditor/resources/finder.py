"""
Finds, in the paper and its folder notes, the data and code the paper itself cites: code
repositories, data archives, accession numbers and direct links to data files.

Only what the paper cites as its material is listed. A reference list is skipped, a repository
named in the running text counts only when its own sentence speaks of data, code or availability
(a tool the authors merely used is not the paper's evidence), and a link the paper presents as
somebody's assessment of it (a replication, a commentary, a correction) is listed but never
downloaded.

@author Cristian Encarnacion
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from auditor.constants import FETCHED_SUBDIR, SECTION_JOIN
from auditor.evidence import announces_correction
from auditor.models import Citation, EvidenceStore, Span, SpanKind
from auditor.verify.citations import MIN_QUOTE_CHARS

KIND_REPOSITORY = "code repository"
KIND_ARCHIVE = "data archive"
KIND_ACCESSION = "accession"
KIND_FILE = "file"
HOST_GITHUB, HOST_ZENODO, HOST_FIGSHARE, HOST_OSF, HOST_GEO, HOST_DIRECT = (
    "github", "zenodo", "figshare", "osf", "geo", "direct")

CITING_KINDS = frozenset({SpanKind.TEXT, SpanKind.FIGURE_CAPTION, SpanKind.README})
SKIPPED_SECTION = "References"
# "github.com/owner/repo/tree/v1.2": the version of the code the paper used, which may not be the latest
GITHUB_VERSION = r"(?:/(?:tree|blob|commit|releases/tag)/([\w.-]+))?"
GITHUB_VERSION_URL = "/tree/{0}"
FOLDER_NOTES = "readme"    # the folder's own notes describe the folder: a link there needs no further context
# A reference list that starts inside a block: nothing below its heading is the paper's own material.
REFERENCES_HEADING = re.compile(r"^\s*(?:(?:\d+|[IVXLC]+)\.?\s+)?(?:references(?: and notes)?|bibliography|"
                                r"literature cited|works cited|referencias|bibliograf[ií]a|références|literatur)"
                                r"\s*[.:]?\s*$", re.I | re.M)
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")   # a repository counts when its own sentence says so
QUOTE_CHARS = 60           # words kept around the link in the citation
MAX_RESOURCES = 12         # downloaded for one paper; any further ones are listed
FETCHED_PREFIX = FETCHED_SUBDIR + "/"
TRAILING = ".,;:)]}>'\"”’"
DATA_FILE = r"\.(?:csv|tsv|tab|xlsx|xlsm|xls|zip|json|rda|rdata|rds|dta|npy|npz)(?:\.gz)?"
URL_END = r"(?=[\s<>()\[\]\"',;]|\.(?:\s|$)|$)"     # "data.csv." ends a sentence; "data.csv.html" is another file
AVAILABILITY = re.compile(r"availab|deposit|repositor|source code|our code|code (?:for|used|to|is|are)|scripts?\b|"
                          r"data (?:and|are|is|were|can|for)|analysis code|supplement|accession|archived|"
                          r"download|reproduc", re.I)
# A tool the authors used, as opposed to the code or data of this paper.
TOOL_USE = re.compile(r"\b(?:we used|was used|were used|using|implemented in|package|library|toolkit|toolbox)\b", re.I)
OWN_MATERIAL = re.compile(r"\b(?:our|this (?:study|paper|work|article|manuscript)|code (?:for|used|to)|scripts?|"
                          r"analysis code|source code|reproduc\w*|deposit\w*|data (?:and|are|is|were))\b", re.I)
# Somebody's assessment of the paper (competition rule 5b): never downloaded.
ASSESSMENT = re.compile(r"replicat\w* (?:by|stud(?:y|ies)|attempts?)|independent(?:ly)? replicat|re-?analy[sz]\w* by|"
                        r"comment(?:ary|s)? (?:on|by|to)|errat(?:um|a)\b|corrigend|retract|peer[- ]review|referee|"
                        r"rebuttal|critique", re.I)
BACK_REFERENCE = re.compile(r"\b(?:its|their|theirs|they|those|these|that (?:study|team|group|analysis|report))\b",
                            re.I)
FIRST_PERSON = re.compile(r"\b(?:our|we|this (?:study|paper|work|article|manuscript))\b", re.I)
# Reasons a cited resource is listed but not downloaded.
REASON_ASSESSMENT = "cited as an assessment of the paper, not as its data or code: listed, not downloaded"
REASON_TOO_MANY = "listed only: more resources are cited than are downloaded for one paper"
REASON_RESTRICTED = "controlled access: an approved application is needed, so it was not downloaded"
REASON_RAW = "raw sequencing archive: too large to download for a review"
REASON_UNSUPPORTED = "listed only: this host is not downloaded automatically"


@dataclass(frozen=True)
class Pattern:
    """How one kind of resource is written in a paper, and what it resolves to."""
    regex: re.Pattern[str]
    kind: str
    host: Optional[str]            # None = listed, never downloaded
    name: str                      # format string over the match groups
    url: str                       # format string over the match groups
    reason: str = ""               # why it is not downloaded (host is None)
    needs_context: bool = False    # only counts next to words about data, code or availability


PATTERNS: tuple[Pattern, ...] = (
    Pattern(re.compile(r"github\.com/\n?([\w.-]+)/\n?([\w.-]+)" + GITHUB_VERSION, re.I), KIND_REPOSITORY, HOST_GITHUB,
            "github.com/{0}/{1}", "https://github.com/{0}/{1}", needs_context=True),
    Pattern(re.compile(r"(?:gitlab\.com|bitbucket\.org)/([\w.-]+)/([\w.-]+)", re.I), KIND_REPOSITORY, None,
            "{match}", "https://{match}", REASON_UNSUPPORTED, needs_context=True),
    Pattern(re.compile(r"(?:zenodo\.org/\n?records?/\n?|10\.5281/\n?zenodo\.\n?)(\d+)", re.I),
            KIND_ARCHIVE, HOST_ZENODO, "Zenodo record {0}", "https://zenodo.org/records/{0}"),
    Pattern(re.compile(r"(?:10\.6084/\n?m9\.figshare\.\n?|figshare\.com/articles/\n?(?:[\w-]+/\n?)*)(\d+)", re.I),
            KIND_ARCHIVE, HOST_FIGSHARE, "Figshare item {0}", "https://figshare.com/articles/dataset/_/{0}"),
    Pattern(re.compile(r"(?:10\.17605/\n?OSF\.IO/|osf\.io/)\n?([a-z0-9]{5})\b", re.I), KIND_ARCHIVE, HOST_OSF,
            "OSF project {0}", "https://osf.io/{0}/"),
    Pattern(re.compile(r"10\.5061/dryad\.[\w.]+", re.I), KIND_ARCHIVE, None,
            "Dryad {match}", "https://doi.org/{match}", REASON_UNSUPPORTED),
    Pattern(re.compile(r"\b(GSE\d{3,})\b"), KIND_ACCESSION, HOST_GEO,
            "GEO {0}", "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={0}"),
    Pattern(re.compile(r"\b(phs\d{6})(?:\.v\d+\.p\d+)?\b"), KIND_ACCESSION, None,
            "dbGaP {0}", "https://www.ncbi.nlm.nih.gov/projects/gap/cgi-bin/study.cgi?study_id={0}", REASON_RESTRICTED),
    Pattern(re.compile(r"\b(syn\d{6,})\b"), KIND_ACCESSION, None,
            "Synapse {0}", "https://www.synapse.org/#!Synapse:{0}", REASON_RESTRICTED),
    Pattern(re.compile(r"\b(EGA[SD]\d{8,})\b"), KIND_ACCESSION, None,
            "EGA {0}", "https://ega-archive.org/search/{0}", REASON_RESTRICTED),
    Pattern(re.compile(r"\b((?:SRP|ERP|PRJNA|PRJEB)\d{4,})\b"), KIND_ACCESSION, None,
            "Sequence archive {0}", "https://www.ncbi.nlm.nih.gov/search/all/?term={0}", REASON_RAW),
    Pattern(re.compile(r"https?://[^\s<>()\[\]\"'?#]+?" + DATA_FILE + r"(?:\?[^\s<>()\[\]\"']*)?" + URL_END, re.I),
            KIND_FILE, HOST_DIRECT, "{match}", "{match}"),
)
GITHUB_NOT_REPOSITORIES = frozenset({"features", "topics", "orgs", "about", "pricing", "marketplace", "sponsors"})


@dataclass
class Resource:
    """One cited resource: what it is, where to get it, and where the paper cites it."""
    name: str
    kind: str
    url: str
    citation: Citation
    host: Optional[str]          # which downloader handles it; None when it is only listed
    reason: str = ""
    key: tuple[str, ...] = ()    # identifiers the downloader needs (owner and repository, record id...)
    ref: str = ""                # the tag, branch or commit of a repository the paper points to, if it names one


def _quote(span: Span, start: int, end: int) -> str:
    """The link with a few words around it, cut at spaces: a verbatim piece of the span."""
    text = span.text
    lo, hi = max(0, start - QUOTE_CHARS), min(len(text), end + QUOTE_CHARS)
    while lo > 0 and not text[lo - 1].isspace():
        lo -= 1
    while hi < len(text) and not text[hi].isspace():
        hi += 1
    return text[lo:hi].strip()


def _sentence(text: str, start: int, end: int) -> str:
    """The sentence that holds text[start:end] (a link has dots, but none followed by a space and a capital)."""
    before = [m.end() for m in SENTENCE_BREAK.finditer(text, 0, start)]
    after = SENTENCE_BREAK.search(text, end)
    return text[(before[-1] if before else 0):(after.start() if after else len(text))]


def _previous_sentence(text: str, start: int) -> str:
    """The sentence before the one that holds text[start]: "A replication was run by X. Its data are at <link>."
    names what the link is in the sentence before it."""
    breaks = list(SENTENCE_BREAK.finditer(text, 0, start))
    if not breaks:
        return ""
    return text[(breaks[-2].end() if len(breaks) > 1 else 0):breaks[-1].start() + 1]


def _is_assessment(text: str) -> bool:
    return bool(ASSESSMENT.search(text)) or announces_correction(text)


def _continues_an_assessment(text: str, start: int, sentence: str) -> bool:
    """The sentence before the link names an assessment and this one does not say the material is the
    authors' own. Right after "An independent replication assessed this paper.", "Replication data are
    available at ..." is that replication's data; only "Our data are available at ..." starts a new subject."""
    if not _is_assessment(_previous_sentence(text, start)):
        return False
    return bool(BACK_REFERENCE.search(sentence)) or not FIRST_PERSON.search(sentence)


def _resource(pattern: Pattern, match: re.Match[str], span: Span) -> Optional[Resource]:
    groups = tuple((g or "").rstrip(TRAILING) for g in match.groups())
    whole = match.group(0).rstrip(TRAILING)
    ref = ""
    if pattern.host == HOST_GITHUB:
        owner, repo, ref = groups[0], re.sub(r"\.git$", "", groups[1]), groups[2]
        if owner.lower() in GITHUB_NOT_REPOSITORIES or not repo:
            return None
        groups = (owner, repo)
    sentence = _sentence(span.text, match.start(), match.end())
    if pattern.needs_context and not _folder_notes(span) and not _own_material(sentence):
        return None
    quote = _quote(span, match.start(), match.end())
    if len(quote) < MIN_QUOTE_CHARS:      # too short to be cited as evidence of where the paper names it
        return None
    host, reason = pattern.host, pattern.reason
    if host is not None and (_is_assessment(sentence) or _continues_an_assessment(span.text, match.start(), sentence)):
        host, reason = None, REASON_ASSESSMENT
    url = pattern.url.format(*groups, match=whole) + (GITHUB_VERSION_URL.format(ref) if ref else "")
    return Resource(name=pattern.name.format(*groups, match=whole), kind=pattern.kind, url=url,
                    citation=Citation(span_id=span.id, quote=quote), host=host, reason=reason,
                    key=groups or (whole,), ref=ref)


def _folder_notes(span: Span) -> bool:
    return span.kind == SpanKind.README and "/" not in span.file and span.file.lower().startswith(FOLDER_NOTES)


def _own_material(sentence: str) -> bool:
    """The sentence offers data or code, and does not merely name a tool that was used."""
    if not AVAILABILITY.search(sentence):
        return False
    return not TOOL_USE.search(sentence) or bool(OWN_MATERIAL.search(sentence))


def _searchable(span: Span) -> str:
    """The text of the span above a reference list, if one starts inside it."""
    heading = REFERENCES_HEADING.search(span.text)
    if heading:
        return span.text[:heading.start()]
    return "" if SKIPPED_SECTION in (span.section or "").split(SECTION_JOIN) else span.text


def identify(store: EvidenceStore) -> list[Resource]:
    """Cited resources in reading order, each one once, the folder notes first (they describe the folder)."""
    spans = [s for s in store.spans if s.kind in CITING_KINDS and not s.file.startswith(FETCHED_PREFIX)]
    spans.sort(key=lambda s: s.kind != SpanKind.README)   # stable: notes first, then the paper as printed
    found: dict[str, Resource] = {}
    for span in spans:
        text = _searchable(span)
        for pattern in PATTERNS:
            for match in pattern.regex.finditer(text):
                resource = _resource(pattern, match, span)
                if resource is None:
                    continue
                known = found.get(resource.name.lower())
                if known is None or (resource.ref and not known.ref and known.host == resource.host):
                    found[resource.name.lower()] = resource     # the mention that names a version is the precise one
    return list(found.values())
