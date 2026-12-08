# Re-analysis of claim C6: Baseline score was strongly correlated with exam score.
# Methods excerpt used [paper.pdf#p1:L21-L25]: "t(118) = 2.78, P = 0.0004, Cohen's d = 0.51. Baseline score was correlated with exam score, r(118) = 0.61, P < 0.001. In a subsample of 20 app users interviewed after the course, mean satisfaction was"
# Generated 2026-12-08 by the paper auditor (module C). Run: python claim_C6.py <paper_folder>
# The last printed line is a JSON object with the recomputed values.
import sys, json, pathlib
import pandas as pd
from scipy import stats

p = pathlib.Path(sys.argv[1]) / "data/trial_data.csv"
df = pd.read_csv(p)
d = df[["baseline_score", "exam_score"]].apply(pd.to_numeric, errors="coerce").dropna()
n = int(len(d))
rec = {}
notes = ""
if n >= 3:
    r, pv = stats.pearsonr(d["baseline_score"], d["exam_score"])
    rec["Correlation baseline vs exam"] = float(r)
    notes = "Pearson r between baseline_score and exam_score over all participants with both values; n=%d, df=%d, two-sided p=%.3g." % (n, n - 2, pv)
else:
    notes = "Too few complete rows to compute the correlation."
exact = (n == 120)
if not exact:
    notes += " n differs from the reported 120."
print(json.dumps({"recomputed": rec, "exact": exact, "notes": notes}))
