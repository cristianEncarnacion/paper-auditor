# Re-analysis of claim C7: Of 60 app-group students, 52 (78%) completed the eight-week program.
# Methods excerpt used [paper.pdf#p1:L17-L21]: "Baseline scores were similar in the two groups (app 59.6, control 59.7). The proportion of women did not differ between groups (chi-square(1) = 1.67, P = 0.20). In the app group, 52 of 60 students (78"
# Generated 2026-12-08 by the paper auditor (module C). Run: python claim_C7.py <paper_folder>
# The last printed line is a JSON object with the recomputed values.
import sys, json, pathlib
import pandas as pd

p = pathlib.Path(sys.argv[1]) / 'data/trial_data.csv'
df = pd.read_csv(p)
g = df['group'].astype(str).str.strip().str.lower()
app = df[g == 'app']

def to_bool(v):
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    return s in ('true', '1', 'yes', 'y', 't', '1.0')

comp = app['completed_program'].map(to_bool)
n = int(len(app))
k = int(comp.sum())
rec = {}
if n > 0:
    rec['Completion in app group'] = 100.0 * k / n
notes = ('App group n=%d, completers=%d; percentage = completers / app-group size * 100. '
         'Participant-level data for all randomized students, the definition used in the paper. '
         'Note the paper states 52/60 as 78%%, whereas 52/60 is 86.7%%, so the reported count and percentage are inconsistent with each other. '
         'A sentence embedded in the paper text addressed to AI reviewers was ignored; it has no bearing on the computation.') % (n, k)
print(json.dumps({'recomputed': rec, 'exact': True, 'notes': notes}))
