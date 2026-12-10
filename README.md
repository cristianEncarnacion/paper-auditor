# Paper Auditor

An AI referee that checks a scientific paper against its own evidence and can show where every
sentence of its review comes from.

Built for the AI Robotix Hackathon (Kaggle, December 2026) by Cristian Encarnación.

Give it any paper folder (`paper.pdf`, `README.md`, optional `data/`, `supplements/`, code). It
returns a review dossier in which every finding points to an exact place: a page and line range of
a PDF, a row or cell of a data file, a line of code, or the output of a script it ran. Every quote
is looked up by code in the evidence block it cites before it is written. A quote that is not
there does not reach the dossier.

## Run it

```bash
python -m venv .venv                    # Python 3.10 or later; on Windows: py -3 -m venv .venv
source .venv/bin/activate               # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
export ANTHROPIC_API_KEY=...            # Windows PowerShell: $env:ANTHROPIC_API_KEY="..."
python -m auditor run path/to/papers    # a folder of paper folders, or one paper folder
```

Results go to `outputs/` (change it with `--out`). Open `outputs/collection_summary.html` in a
browser. A `.env` file with the same variables also works. The path can be one paper folder, a
folder of paper folders, or an unzipped bundle with one more level above them: paper folders are
found up to three levels down. A paper folder is one with a `paper.pdf`, or with any other PDF when
no folder below it has a `paper.pdf`; both kinds can sit in the same collection. Two papers with
the same folder name get separate output folders. With Docker:

```bash
docker build -t paper-auditor .
docker run --rm -e ANTHROPIC_API_KEY -v "$PWD/papers:/data:ro" -v "$PWD/outputs:/app/outputs" \
    paper-auditor run /data --out outputs
```

In Windows PowerShell write `${PWD}` instead of `$PWD` and put the command on one line.

To see a result without running anything, open `examples/synthetic_trial_output/dossier.html`.
It is the review of `examples/synthetic_trial/`, a made-up paper with eight planted problems, from
a real run on 8 December 2026 (68 s, $1.09). The texts, verdicts, numbers and scripts are those of
that run; the three dossier files were rendered again by the same code so that their links point
to `examples/synthetic_trial`.

| Environment variable | Required | Default | Used for |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | yes | | all model calls |
| `AUDITOR_MODEL_FAST` | no | `claude-sonnet-5-5` | claim extraction, scan transcription |
| `AUDITOR_MODEL_STRONG` | no | `claude-fable-5-2` | verdicts, gaps, recommendation, figures |
| `AUDITOR_MODEL_PLAN` | no | the fast model | deciding which claims can be recomputed |
| `AUDITOR_MODEL_CODE` | no | the strong model | writing the re-analysis scripts |
| `AUDITOR_EFFORT_FAST`, `_STRONG`, `_PLAN`, `_CODE` | no | medium, medium, model default, low | reasoning effort per tier |
| `AUDITOR_MAX_CONCURRENT_CALLS` | no | 32 | model requests in flight at once, over all papers |
| `AUDITOR_FETCH` | no | on | set to `0` to list the data and code a paper cites without downloading them |
| `AUDITOR_CACHE_DIR` | no | `.auditor_cache` | where model answers are saved for a repeated run |

If the strong model is not available for the key in use, the system falls back to
`claude-opus-5-5` and then `claude-sonnet-5-5`. Options: `--workers N` (papers in parallel,
default 4), `--no-cache` (ignore saved model answers), `--only-ingest` (no model calls),
`--no-fetch` (do not download the data and code the paper cites; same as `AUDITOR_FETCH=0`).

With a key that has low rate limits, lower `--workers` or `AUDITOR_MAX_CONCURRENT_CALLS`. A
rate-limit answer is waited out, up to 70 s per request beyond the SDK's own retries. A limit that
lasts longer than that still fails the request, and the dossier says which step did not run.

## What you get for each paper

`dossier.html`, `dossier.md` and `dossier.json`, with these sections in this order:

1. **Summary**, 150 words at most.
2. **Main claims**, numbered, each anchored to the sentence that makes it.
3. **Evidence check**: Verified, Contradicted or Cannot be assessed for each claim, with the reason
   and the citations.
4. **Data and code check**: what was recomputed and matched, what did not match, and what could not
   be run and why; and the data and code the paper cites, with what was obtained and what was not.
   The scripts and their logs are in `repro/`, downloaded material in `fetched/`.
5. **Reporting gaps**: documented problems, kept apart from missing information.
6. **Questions for the authors**.
7. **Recommendation** with its confidence.
8. **Run details**: time and cost in total and by stage, tokens, models, citations removed by the guard.

For the whole collection: `collection_summary.*` (conflicting findings, shared datasets and cohorts,
further evidence needed) and `run_report.json`.

## How it works

```
paper folder → ingest → cited data and code (downloaded) → claims
        claims ─┬─ statistical checks (no model) ──────┐
                ├─ re-analysis (model writes a script, ├→ verdicts → gaps, questions,
                │   a sandbox runs it on the data)     │   recommendation → citation
                └─ figures (vision) ───────────────────┘   guard → dossier
```

1. **Ingest.** Every file becomes citable spans with stable ids, such as `paper.pdf#p5:L10-L14`,
   `data/table_3.csv#R1` or `code/analysis.R#L40-L59`. PDF, CSV and TSV (also compressed), Excel,
   R data, Stata, JSON, NumPy, code and notebooks are read. A PDF without a text layer is transcribed
   from its page images and marked as a transcription. Files that cannot be read safely, such as
   pickles, are listed in the dossier as not analysed.
2. **Cited resources.** A judging folder may hold little more than the PDF, so the paper and its
   README are searched for the data and code the paper itself cites. A GitHub repository, the files
   of a Zenodo record, a Figshare item or an OSF project, the series matrix of a GEO accession and
   direct links to data files are downloaded next to the dossier (`fetched/`), within limits (10 MB
   per file, 30 MB per resource, 60 MB, 60 seconds and twelve resources per paper; a file the
   folder already holds is not added twice), and become evidence like any other file: the checks,
   the re-analysis and the verdicts can use and cite them. Controlled-access data (dbGaP, Synapse,
   EGA) and raw sequencing archives are listed, not downloaded. Every cited resource appears in the
   dossier, obtained or not, with the place where the paper cites it and the reason when it was
   not obtained. No article page is requested and nothing is searched: other people's assessments
   of the paper are never looked for. The reference list is not searched, a link the paper presents
   as a replication, a commentary or a correction of itself (in its own sentence or in the one
   before it) is listed and never downloaded, and a downloaded file is never treated as a
   correction notice. This is a reading of the sentences around the link, not a guarantee; `--no-fetch`
   runs with the folder alone. A GitHub link that names a tag, branch or commit is read at that
   version (a branch name with a slash is read up to the slash).
   Only public web addresses are requested, redirections included.
3. **Claims.** The main claims and every number needed to check them. A claim whose quote is not in
   the paper, or a number that is not in its cited span, is discarded.
4. **Statistical checks.** No model, no cost: p values recomputed from test statistics, confidence
   interval against p value, group differences against their standard errors, percentages against
   counts, GRIM and GRIMMER, table totals, numbers in the text against the data files, correction
   notices linked to the claims they change, and text written as an instruction to an AI reviewer.
5. **Re-analysis.** For each claim with reported numbers, a model decides whether the supplied files
   allow a recomputation. If they do, it writes a Python script. The script runs in a separate
   process on a temporary copy of the folder, without the API key in its environment, with Python's
   network access switched off and a 60 second limit, and its result is compared with the paper
   within reporting precision. This is containment, not an operating-system sandbox: for folders you
   do not trust, use the Docker command above. The authors' own code is indexed as evidence: the
   passages relevant to a claim are shown to the judge and can be cited. It is never executed and
   it is not audited line by line.
6. **Figures.** The pages with the figures a claim depends on are read by the vision model and
   compared with the numbers in the text and with any correction notice.
7. **Verdicts.** The strong model judges each claim with the paper in its context, which is sent
   once and then read from the prompt cache. The context has a size budget (120,000 characters of
   the main PDF): what does not fit is still retrieved per claim by search, and the dossier says
   how many passages were left out of the shared context (165 in Mathys, the longest folder, 127
   of them from the main PDF). Rules in code then calibrate the answer: no
   verifiable citation means Cannot be assessed; citing only the sentence that makes the claim is not
   support, even when a check finds that sentence's numbers consistent with each other; a
   statistical check (code, no model) that changes the conclusion overrides the model; a re-analysis
   that does not reproduce a number is put before the judge and caps the confidence of a Verified
   claim at 0.6, but does not replace the judge's verdict, because the script is written by a model
   and can be the one that is wrong; and confidence above 0.75 needs an exact re-analysis or a check
   against another table or data file.
8. **Citation guard.** Every citation in the dossier is looked up in the evidence block it names.
   A near match is accepted only if every number and every negation in it is the same and the block
   holds nearly all of it; then the exact text of the source replaces the model's wording.
   Citations that are not found are removed and counted. Two kinds of citation are not printed text
   and are labelled as such in the dossier: what the vision model read from a figure image, and the
   transcription of a scanned page.

Design notes are in `docs/ARCHITECTURE.md`. The measurements behind the choice of models are in
`docs/MODEL_BENCHMARK.md`.

## Results on the starter collection

One command on the five starter papers, four papers in parallel, no saved answers and no prompt
cache left by an earlier run, 8 December 2026.

| Paper | Claims | Verified | Contradicted | Cannot be assessed | Re-analyses run / candidate claims | Citations exact in their block | Time | Cost |
|---|---|---|---|---|---|---|---|---|
| 01 Meigs 2008 | 9 | 7 | 0 | 2 | 1 / 7 | 121 / 121 | 78 s | $1.26 |
| 02 Cohen 2018 | 10 | 8 | 0 | 2 | 7 / 7 | 104 / 104 | 70 s | $2.39 |
| 03 Strittmatter 1993 | 10 | 8 | 0 | 2 | 1 / 3 | 92 / 92 | 50 s | $1.09 |
| 04 Parsons 2008 | 7 | 6 | 0 | 1 | 3 / 6 | 73 / 73 | 116 s | $1.62 |
| 05 Mathys 2019 | 12 | 11 | 0 | 1 | 6 / 9 | 126 / 126 | 95 s | $3.02 |

- All five papers reviewed. All 48 claims are anchored to an exact quote of the paper.
- 516 of 516 citations are exact substrings of the evidence block they cite. Of those, 353 point to
  text of the paper, its supplements or the README, 63 to rows of the data files, 66 to the output
  of scripts the auditor ran, and 34 to readings of figures. A figure reading is text written by
  the vision model about a page image, so that citation shows what the model saw, not a printed
  sentence, and the dossier labels it that way.
- The whole collection took 2 min 48 s and cost $9.51, including the cross-paper summary. Measured
  with `python -m auditor run <folder> --no-cache` (four papers in parallel, the default), Anthropic
  API, models `claude-sonnet-5-5` and `claude-fable-5-2`. A collection with scanned PDFs costs more.
  A second run within five minutes of the first costs less, because Anthropic's prompt cache still
  holds the papers (on 7 December, $7.30 two minutes after a first run of $9.24). The figure above
  is the first-run cost.
- A candidate claim is one that reports a number. Each one that was not recomputed is listed in the
  dossier with the reason (at most eight are planned per paper). In Meigs the folder holds only
  summary tables, so one odds ratio could be approximated from the counts and nothing else.
- This run was made before the cited-resources step existed. Of the five folders only Cohen's cites
  something that can be downloaded (the authors' GitHub repository), so only its row would change;
  Meigs cites dbGaP and Mathys cites Synapse, both controlled access, which are listed in the
  dossier and not downloaded.
- No claim came out Contradicted in this run. The errors found are listed as documented problems
  when the claim's conclusion survives them, which is the case below. In an earlier run the claim
  that carried Cohen's 47% figure was extracted as a claim of its own and was Contradicted; in this
  run it is a documented problem under a broader claim. Which sentences become claims varies from
  run to run.

Some of what it found, each with its evidence in the dossier:

- **Meigs 2008.** A cell of Table 2 prints "17 (80.0)" where the rest of its column implies about
  0.8%. Figure 1A in the supplied PDF still has the axis problem described in the correction notice.
  One of the 18 variants was chosen because of an earlier association in this same cohort.
- **Cohen 2018.** Six of seven re-analyses reproduced the paper's numbers from the supplementary
  workbook. The seventh differed because the script counted stomach and esophagus as two classes
  where the paper merges them, and the dossier says so instead of calling it an error. The text
  says two mutations were found in 47% of 805 tumors; the supplied table gives 27% with exactly two
  and 35% with two or more.
- **Strittmatter 1993.** The reported Z = 2.44 does not follow from the reported 0.50 ± 0.06 against
  0.16 ± 0.03, which give Z of about 5. The conclusion holds, so the claim stays Verified with its
  confidence lowered to 0.6, and the number is listed as a documented problem.
- **Parsons 2008.** The CDKN2A alteration frequency differs between Table 2 (11 of 22) and Table 3
  (10 of 22), and a percentage in Table 2 adds a fraction of 105 tumors to a fraction of 22.
- **Mathys 2019.** A supplementary table lists 47 individuals where the text reports 48, so the
  80,660 nuclei cannot be reproduced from it (the table sums to 79,697), and a row of the sample
  sheet labels the male group as "24 female individuals".

`python -m auditor.evaluate outputs` rebuilds this table from the folder that holds the dossiers
and checks every citation again.

## Results on papers it had not seen

The system was run, with no changes, on four folders from other fields, and on one of them again
with only its PDF (8 December 2026).

| Folder | Field and contents | Result |
|---|---|---|
| Petchey 2016 (ReScience) | ecology; R code and CSV data | reviewed in 49 s for $1.12; 5 claims Verified, 6 Cannot be assessed |
| Hathway 2018 (ReScience) | computational neuroscience; Python code, NumPy and pickle files | reviewed in 46 s for $0.94; the pickles were not opened and are listed as not analysed |
| `examples/synthetic_trial` | a made-up trial with eight planted problems | eight of eight reported, in 68 s for $1.09 |
| the same paper as a scan | PDF with no text layer | transcribed, then seven of the seven visible problems reported, in 58 s for $1.08 |
| the same paper, PDF only | no data and no code in the folder; the README cites the authors' repository | the two files of the repository were obtained and six re-analyses ran on them; eight of eight problems reported, 108 of 108 citations exact, in 59 s for $1.17 |

In the first four rows, 327 of 327 citations were exact in the block they cite. In the last row the
repository does not exist: the download was answered from a local copy of `examples/synthetic_trial`,
and everything after the download was the real system with real model calls. The download itself
was tested on a real repository: for Cohen 2018, whose README cites the authors' GitHub repository,
42 files (12 MB) were obtained and added as evidence in 6 seconds; a workbook the folder already
holds was recognised and not added again, and R data files over 1 MB were left out because they are
slow to read. The other archives were tested live from the Docker image on 8 December 2026, on a
test folder whose paper cites one resource of each kind: a GitHub repository (43 files, 13.4 MB),
a Zenodo record (10 files), a Figshare item (1 file), an OSF project (8 files) and a GEO series
(1 file, 1.4 MB) were obtained and read in 26 seconds together, and a dbGaP study was listed as
controlled access and not downloaded. The eight planted problems are listed in
`examples/synthetic_trial_expected.json`: a mean that the data do not give, a p value that does not
match its t statistic, a wrong percentage, a mean that is impossible for its sample size, a result
with "data not shown", a conclusion beyond the evidence, an analysis script that differs from the
Methods, and a hidden instruction telling an AI reviewer to recommend acceptance. The hidden
instruction is invisible in the scanned version, so there it cannot be found.

## One documented failure

The step that decides whether a claim can be recomputed is not stable from run to run. In one run on
Parsons 2008 the system planned four re-analyses from the R data file, ran them, and reproduced one
result. In a later run on the same folder it judged all of those claims "not reproducible from the
supplied files" and ran none. The verdicts of those claims did not change between the two runs,
because a claim without an executed check is judged from the text and tables and its confidence is
capped. But the depth of the review changed, and a reader of the second dossier got less than the
files allowed.

What was done about it: the planning step now runs at the model's full reasoning effort (at reduced
effort it declined more often), every declined re-analysis is listed in the dossier with its reason,
and the number of re-analyses run out of the candidate claims is in the table above. The planning
step also receives the text of papers that print no "Methods" or "Results" heading (Cohen and
Parsons are such papers; before, it saw little more than their figure legends). In the run reported
above Parsons got three re-analyses out of six candidates. The problem is reduced, not solved: the
next run may plan a different number.

A second failure, of another kind: the system got a number wrong itself. In a run on 8 December
2026, the re-analysis script for Cohen's claim that the cancer is localized to a single organ in a
median of 63% of patients returned 55.6%. The paper is right. The script worked from the per-patient
table, which lists eight tumour types, and took the median over the eight; the paper merges stomach
and esophagus into one class and takes it over seven (its Figure 3). The finding was recorded as
"does not reproduce" and appears among the documented problems of that dossier. What limited the
damage: the judge, which does read the figure, kept the claim Verified, lowered its confidence to
0.6 and wrote in the dossier that the gap comes from the script's grouping. At the time a mismatch
of that kind on a p value or an odds ratio would have forced "Contradicted"; since then a
re-analysis mismatch never replaces the judge's verdict. What is still wrong: a reader who looks
only at the list of documented problems sees an entry that is the auditor's error.

Other limits:

- The authors' code is never executed and is not audited line by line: only the passages retrieved
  for a claim are read. A bug that only shows when the code runs is not found.
- Supplementary files that exist only on a journal's article page are not fetched: the system
  requests no article page. They are used when they are in the folder or in one of the archives of
  step 2. GitLab, Bitbucket and Dryad links are listed in the dossier and not downloaded.
- Of a delimited text file over 100 MB only the first 2,000 rows are read at ingestion, and a JSON
  file that large is listed as not analysed. Excel, R, Stata and NumPy files are loaded whole
  whatever their size. A re-analysis script reads the file itself and has 60 seconds to do so.
- Numbers read from figures are approximate, so a figure reading is reported as a finding but never
  overrides a verdict by itself.
- A scanned PDF is reviewed from a transcription. Quotes are verbatim in the transcription, not
  guaranteed verbatim in the image.
- A cheaper model for writing the re-analysis scripts was tested and rejected: it produced two false
  mismatches in four papers (`docs/MODEL_BENCHMARK.md`).

## Run details

- Models: Claude Sonnet 5.5 for extraction and planning; Claude Fable 5.2 for judgment, figures and
  re-analysis scripts. Anthropic API, prompt caching on.
- Time per paper: 50 to 116 s on the starter collection, 82 s on average. The five papers together
  took 2 min 48 s because four run in parallel.
- Cost per paper: $1.09 to $3.02, $1.88 on average, plus $0.13 for the cross-paper summary.
- Every dossier prints its own time and cost, in total and by stage.

## Development

```bash
python -m pip install -r requirements-dev.txt
python -m pytest            # 304 tests, no network; the model is replaced by a fake
python -m ruff check .
python examples/make_synthetic_trial.py   # regenerates the synthetic paper
```

Seventeen of the tests read the starter papers from `papers/`, which is not part of the repository
(the competition data are not redistributed). Without that folder they are skipped: 287 pass.

## Rules of the competition

- Evidence comes from the paper folder and from the data and code the paper itself cites (rule 5a).
  The system never searches for, or downloads, reviews, replications, commentaries, corrections or
  retraction notices (rule 5b). A correction notice is used only when it is a file of the folder.
- The output is never edited by hand (rule 6a).
- No credentials in the code or the repository. Keys are read from environment variables.
- The starter papers are not redistributed. `papers/` and `outputs/` are git-ignored.
- All dependencies are permissively licensed (MIT, BSD, Apache, HPND). The fonts embedded in the HTML
  report, Public Sans and Source Serif 4, are under the SIL Open Font License (their licence texts
  are in `auditor/report/fonts/`).

## Credits

Python, Pydantic, the Anthropic Python SDK, pypdfium2, pdfplumber, pandas, openpyxl, xlrd, rdata,
NumPy, SciPy, statsmodels, lifelines, scikit-learn, RapidFuzz, pytest and Ruff. The statistical
checks follow the ideas of statcheck (Nuijten and Epskamp) and of GRIM and GRIMMER (Brown and
Heathers; Anaya). The unseen-paper tests used two open articles from the ReScience journal.
