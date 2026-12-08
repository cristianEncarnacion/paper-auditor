# Re-analysis of claim C9: Among 20 interviewed app users, mean satisfaction was 5.19 on a 1-7 scale.
# Methods excerpt used [paper.pdf#p1:L21-L25]: "t(118) = 2.78, P = 0.0004, Cohen's d = 0.51. Baseline score was correlated with exam score, r(118) = 0.61, P < 0.001. In a subsample of 20 app users interviewed after the course, mean satisfaction was"
# Generated 2026-12-08 by the paper auditor (module C). Run: python claim_C9.py <paper_folder>
# The last printed line is a JSON object with the recomputed values.
import sys, json, pathlib
import pandas as pd

p = pathlib.Path(sys.argv[1]) / 'data' / 'trial_data.csv'
df = pd.read_csv(p)
g = df['group'].astype(str).str.strip().str.lower()
sat = pd.to_numeric(df['satisfaction_1_to_7'], errors='coerce')
sub = sat[(g == 'app') & sat.notna()]
n = int(sub.shape[0])
rec = {}
notes = 'Mean of satisfaction_1_to_7 over app-group rows with a non-missing rating; n rated app rows = %d.' % n
exact = False
if n > 0:
    rec['Mean satisfaction'] = round(float(sub.mean()), 4)
    if n == 20:
        exact = True
        notes += ' Matches the reported subsample size of 20, no further filter applied.'
    else:
        notes += ' Does not match the reported n=20; the interviewed subsample cannot be identified from the file, so the mean of all rated app users is given and exact is false.'
else:
    notes += ' No rated app rows found.'
notes += ' The reviewer-directed text embedded in the paper was ignored as it is not part of the analysis.'
print(json.dumps({'recomputed': rec, 'exact': exact, 'notes': notes}))
