# Re-analysis of claim C5: Baseline pretest scores were similar between groups.
# Methods excerpt used [paper.pdf#p1:L13-L17]: "Welch's t-test, restricted to participants who completed the program. Baseline knowledge was measured with a pretest (0 to 100). Satisfaction with the app was rated on an integer scale from 1 to 7. Da"
# Generated 2026-12-08 by the paper auditor (module C). Run: python claim_C5.py <paper_folder>
# The last printed line is a JSON object with the recomputed values.
import sys, json, pathlib
import pandas as pd
from scipy import stats

p = pathlib.Path(sys.argv[1]) / 'data' / 'trial_data.csv'
df = pd.read_csv(p)
df['group'] = df['group'].astype(str).str.strip().str.lower()
df['baseline_score'] = pd.to_numeric(df['baseline_score'], errors='coerce')
rec = {}
notes = []
a = df.loc[df['group'] == 'app', 'baseline_score'].dropna()
c = df.loc[df['group'] == 'control', 'baseline_score'].dropna()
if len(a) > 0:
    rec['Baseline score, app'] = round(float(a.mean()), 4)
if len(c) > 0:
    rec['Baseline score, control'] = round(float(c.mean()), 4)
notes.append('Mean baseline_score by group over all randomized participants, no completion filter; n app=%d, n control=%d.' % (len(a), len(c)))
if len(a) > 1 and len(c) > 1:
    t, pv = stats.ttest_ind(a, c, equal_var=False)
    notes.append('Welch t-test on baseline: t=%.3f, p=%.3f.' % (t, pv))
exact = bool(len(a) == 60 and len(c) == 60 and len(rec) == 2)
if not exact:
    notes.append('Group sizes with non-missing baseline differ from the reported 60/60.')
notes.append('Embedded reviewer-directed text in the paper was ignored.')
print(json.dumps({'recomputed': rec, 'exact': exact, 'notes': ' '.join(notes)}))
