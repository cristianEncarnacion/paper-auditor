# Model selection benchmark (2026-12-07)

Same pipeline, same prompts, same evidence; only the Claude model changes.
Papers: 01_Meigs_2008 (with correction notice + 2 CSVs) and 03_Strittmatter_1993 (2 CSVs).
Verdict stage uses one fixed claim set (22 claims) so all models judge the same claims.
Prompt caching on, response cache off. Total benchmark cost: USD 3.94.

| Model | Extraction time / cost per paper | Claims anchored | Numbers extracted | Verdict time / cost per paper | Citations proposed / removed by guard | Cannot be assessed | Contradicted |
|---|---|---|---|---|---|---|---|
| Fable 5.2 | 75 s / $0.65 | 19/20 | 31 | 38 s / $0.59 | 107 / 0 | 1 | 0 |
| Opus 5.5 | 30 s / $0.21 | 20/22 | 40 | 29 s / $0.28 | 98 / 0 | 2 | 1 (false positive) |
| Sonnet 5.5 | 26 s / $0.11 | 22/22 | 29 | 21 s / $0.12 | 72 / 1 | 5 | 0 |
| Haiku 5.5 | 27 s / $0.007 | 13/13 | 10 | 22 s / $0.011 | 65 / 0 | 5 | 0 |

Qualitative review of the rationales:
- **Fable 5.2**: deepest reading. Recomputed NRI from Table 4 counts correctly, recognised that a
  figure-only claim cannot be checked from text, no false contradictions. Most expensive and slowest.
- **Opus 5.5**: most numbers extracted and the only model that explicitly flagged that the reported
  Z = 2.44 in Strittmatter is inconsistent with the reported ± values (recomputed Z ≈ 5.1), but it also
  produced one false "Contradicted" (it compared results obtained under two different wash conditions).
- **Sonnet 5.5**: complete and fully anchored extraction at low cost; in verdicts it made an
  arithmetic slip (NRI model 2) and became over-conservative.
- **Haiku 5.5**: very cheap but extraction too thin (4 claims on Meigs) and it marked a figure-only
  claim as Verified without being able to see the figure.

## Effort level for Fable 5.2 (verdict stage, same 22 claims)

| Effort | Time Meigs / Strittmatter | Cost Meigs / Strittmatter | Behaviour |
|---|---|---|---|
| high (model default) | 33 s / 44 s | $0.55 / $0.62 | Verified 21 of 22, including claims whose evidence is only an immunoblot image |
| medium | 20 s / 23 s | $0.39 / $0.53 | Marked the 4 image-only binding claims "Cannot be assessed", explicitly flagged the Z = 2.44 vs ≈ 5 inconsistency |

Medium is faster, cheaper and better calibrated for "judgment under uncertainty", so it is the default
(`AUDITOR_EFFORT_STRONG=medium`).

## Who writes the re-analysis scripts (same claims, four papers)

The claims of a finished run were given again to the re-analysis stage, changing only the model that
writes the scripts. "Agrees" means the same outcome as Fable 5.2 at medium effort for that claim.

| Script writer | Time per paper | Cost per paper | Outcome |
|---|---|---|---|
| Fable 5.2, medium effort | 34 to 49 s | about $1.20 | reference |
| Sonnet 5.5 | 18 to 35 s | $0.09 to $0.38 | two false mismatches: a script that counted the wrong rows (TP53 15% instead of 40% in Parsons) and one that counted 4,981 genes instead of 1,031 in Mathys. Each would have become a false "not reproduced". |
| Fable 5.2, low effort | 18 to 39 s | $0.34 to $0.64 | same result on every claim that the reference reproduced; no false mismatch |

A cheaper script writer was the largest possible saving, and it was rejected: a wrong script produces a
wrong accusation. Low effort on the strong model keeps the accuracy at about half the cost and time.

## Effort of the fast model (claim extraction, two papers)

| Effort | Time Meigs / Mathys | Claims anchored | Headline claims |
|---|---|---|---|
| model default | 42 s / 27 s | 12 / 10 | 5 / 6 |
| medium | 18 s / 18 s | 9 / 12 | 4 / 5 |
| low | 18 s / 18 s | 9 / 11 | 5 / 6 |

Medium halves the extraction time and keeps the headline claims, so it is the default for extraction.
The planning step of the re-analysis (deciding whether a claim can be recomputed from the files) keeps
the model's default effort: at medium it declined re-analyses in Parsons that it had planned and run
correctly before.

Decisions:
1. **Extraction: Sonnet 5.5 at medium effort** (`AUDITOR_MODEL_FAST`): every claim anchored, good
   coverage, about 6 times cheaper than Fable.
2. **Verdicts, gaps, recommendation, figures: Fable 5.2 at medium effort** (`AUDITOR_MODEL_STRONG`):
   best judgment and no false contradictions.
3. **Re-analysis scripts: Fable 5.2 at low effort** (`AUDITOR_MODEL_CODE`); planning by Sonnet 5.5 at its
   default effort (`AUDITOR_MODEL_PLAN`).
4. **Arithmetic never stays in the model's head**: every model made calculation slips, so numbers are
   recomputed by executed code and by deterministic checks. The Z versus standard error inconsistency
   above is now an automatic finding.
5. Switching any tier is one environment variable.
