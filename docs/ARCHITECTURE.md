# Paper Auditor: architecture

Given any paper folder (`paper.pdf`, `README.md`, optional `data/`, `supplements/`, code), the system
writes a review dossier in which every finding points to an exact, verifiable place in the folder.

## Design decisions, by scoring criterion

| Criterion | What the system does about it |
|---|---|
| Review quality | It redoes the analysis. For each claim with reported numbers, a model writes a Python script, the script runs on the supplied data in a sandbox, and the result is compared with the paper within reporting precision. Deterministic statistical checks and a visual reading of the figures run next to it. |
| Traceability | Every citation is a span id plus a quote. A citation guard looks each quote up in the evidence block it names; a quote found elsewhere in the same file is re-pointed, a near match is accepted only when all its numbers agree, and anything else is removed. A fabricated citation cannot reach the output. |
| Judgment under uncertainty | Rules written in code calibrate every verdict: no verifiable citation means "Cannot be assessed"; citing only the sentence that makes the claim is not support; a statistical check that changes the conclusion overrides the model, and a re-analysis mismatch caps confidence without replacing the judge. What was not checked is listed, with the reason. |
| Speed and cost | Deterministic checks cost nothing. The paper is sent once and read from the prompt cache by every later call. The analyses run side by side and claims are judged in parallel. Time and cost are measured per paper and per stage and printed in every dossier. |
| Reproducibility | One command on any folder with that layout. Pinned dependencies, key from an environment variable, Dockerfile. The network is used for the model API and, unless switched off, to download the data and code the paper cites. |

## Pipeline

```
paper folder
   │
   ▼
ingest ─────────────► EvidenceStore: citable spans with stable ids
   │                   (PDF lines, tables, captions; data rows and cells; code and README lines)
   ▼
transcribe scans ───► only for PDFs without a text layer (vision model, marked as transcription)
   ▼
cited resources ────► data and code the paper cites (GitHub, Zenodo, Figshare, OSF, GEO, data files):
   │                   downloaded within limits into fetched/ and added to the store; the rest listed
   ▼
claims ─────────────► main claims + every reported number, each anchored to a verbatim quote
   │
   ├─► statistical checks (no model)     p from test statistics, CI vs p, group differences,
   │                                     percentages, GRIM/GRIMMER, totals, text vs data,
   │                                     correction notices, hidden instructions to AI reviewers
   ├─► re-analysis (model writes code,   scripts and logs saved under repro/
   │    sandbox runs it)
   ├─► figures (vision)                  numbers read off the plots vs the text
   ▼
verdicts ───────────► one call per claim, in parallel, then the calibration rules
   ▼
gaps, questions, recommendation
   ▼
citation guard ─────► dossier.json · dossier.md · dossier.html · collection_summary.*
```

The three analyses and the prompt-cache warm-up run in a thread pool. Each one is isolated: if one
fails, the review continues and the dossier says which part did not run.

## Package layout

```
auditor/
  models.py          the contract: Span, EvidenceStore, Claim, Finding, ReproAttempt,
                     ClaimAssessment, ReportingGap, Dossier, CollectionSummary, RunStats
  constants.py       file names and pipeline stage names shared across packages
  evidence.py        read-only questions about a store (main document, correction notices, datasets)
  llm.py             Claude client: model tiers, effort, prompt caching, fallback chain, cost accounting
  pipeline.py        the stages above for one paper, and the cross-paper summary
  cli.py             `python -m auditor run <path>`
  evaluate.py        `python -m auditor.evaluate <outputs>`: re-checks every citation, prints metrics
  ingest/            pdf.py, data.py (csv, tsv, xlsx, xls, rda, rds, dta, json, npy, npz, zip), transcribe.py
  resources/         finder.py (what the paper cites and where), downloader.py (bounded downloads)
  claims/            extraction, anchoring of quotes and numbers
  checks/            one module per statistical check, plus the shared parser
  reproduce/         prompts.py, runner.py, sandbox.py, compare.py
  figures/           locate.py (which figure supports which claim), vision.py
  verify/            citations.py (the guard), retrieval.py (BM25 over spans), assess.py (verdicts, synthesis)
  report/            markdown.py, html.py, collection.py, assets.py (CSS, JS, embedded fonts)
tests/               one folder per package; no network, the model is replaced by a fake
examples/            a synthetic paper with eight planted problems, and the script that generates it
docs/                this file and the model benchmark
```

Every package imports its types from `models.py` and reaches a model only through `llm.py`.

## Evidence spans

A span is the unit of citation. Ids are stable and readable:

| Id | Meaning |
|---|---|
| `paper.pdf#p3:L12-L15` | lines 12 to 15 of page 3 |
| `paper.pdf#p5:T2`, `paper.pdf#p6:CAP1` | second table on page 5, first caption on page 6 |
| `data/table_3.csv#R4` | row 4 of a delimited file |
| `data/s.xlsx#Sheet1!A5:G5` | a cell range of a workbook |
| `data/x.rda#Obj!R1` | row 1 of an object in an R data file |
| `code/analysis.R#L40-L59` | lines of a code file |
| `repro/claim_C1.py#OUT` | the output of a script the auditor ran |

## Verdict rules (in code, after the model answers)

1. No citation that survives the guard: "Cannot be assessed".
2. The only citations are the claim's own sentence: "Cannot be assessed" (no circular support). A
   check that only finds that sentence's numbers consistent with each other does not change this.
3. A statistical check (code, no model) contradicts the claim and changes its conclusion:
   "Contradicted", whatever the model said. The check must carry its own verified citation, and a
   statistical contradiction is tied to a claim only if they share two distinctive numbers
   (significance thresholds such as 0.05 or 0.001 do not count). If the conclusion holds and only a
   number is off, the verdict stays and the confidence is capped. A re-analysis that does not
   reproduce a number is shown to the judge and caps a Verified claim at 0.6; it does not replace
   the verdict, because its script is written by a model and can itself be wrong.
4. Confidence above 0.75 needs an exact re-analysis of the data or a check against a block other
   than the claim's own sentence (a table, a data row). A re-analysis whose script says it only
   approximates the paper's method does not count.
5. Citations of a finding that could not itself be assessed are shown with the claim, but they do not
   count as its evidence.
6. A "documented problem" without a verifiable citation is dropped.

## Safety

- Downloads go only to the hosts of the resources the paper cites, are limited in size and time,
  refuse local and numeric addresses and names that resolve to private ones (at every redirection
  too), keep only file types the auditor reads, and unpack archives without leaving their folder
  (drive letters and Windows device names included). Downloaded code is read, never executed.
- Files of the folder are data. Prompts say so, and a check reports text written as an instruction to
  an automated reviewer.
- The authors' code is indexed as evidence and quoted where a verdict relies on it; it is never executed.
- Pickle, joblib and similar formats are never opened (they can run code when loaded). They are listed
  in the dossier as not analysed.
- Scripts written by the model run in a separate process, from a temporary folder that holds a copy
  of the paper's files (links and hidden files are not copied), without the API key in their
  environment, with Python's network access switched off and a 60 second limit. Scripts that try to
  unpickle or build code at run time are refused before they run. This is containment, not an
  operating-system sandbox: a hostile folder should be reviewed inside the Docker image.
- Links inside a paper folder are never followed, so a folder cannot pull in files from outside it.
- The HTML report is a single static file: no external requests, a Content-Security-Policy with the
  hash of its one inline script, and links restricted to relative paths.

## Models

| Tier | Default | Used for |
|---|---|---|
| fast | Claude Sonnet 5.5, medium effort | claim extraction, scan transcription |
| plan | Claude Sonnet 5.5, the model's default effort | deciding which claims can be recomputed |
| strong | Claude Fable 5.2, medium effort | verdicts, gaps, questions, recommendation, figures |
| code | Claude Fable 5.2, low effort | re-analysis scripts |

The choice is backed by measurements in `docs/MODEL_BENCHMARK.md`. Each tier is one environment
variable. If the strong model is not available for the key in use, the client falls back to
Claude Opus 5.5 and then Claude Sonnet 5.5.

## Output layout

```
outputs/
  <paper_id>/
    dossier.html  dossier.md  dossier.json
    evidence.json  claims.json  findings.json
    repro/claim_C3.py  repro/claim_C3.log
    figures/…png
    fetched/<resource>/…      data and code the paper cites, when downloaded
    work/                     page images and other intermediate files
  collection_summary.html  collection_summary.md  collection_summary.json
  run_report.json
```

## Competition rules the design respects

- Evidence comes from the paper folder and from the data and code the paper itself cites (rule 5a).
  The system never searches for, or downloads, reviews, replications, commentaries, corrections or
  retraction notices (rule 5b). A correction notice is used only when it is a file of the folder.
- No credentials in the repository. The starter papers are not redistributed (`papers/` is git-ignored).
- All dependencies are permissively licensed (MIT, BSD, Apache, HPND). The embedded fonts are under the SIL
  Open Font License.
