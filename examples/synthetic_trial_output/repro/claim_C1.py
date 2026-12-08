# Re-analysis of claim C1: The app group had a higher mean final exam score than the control group, a statistically significant difference.
# Methods excerpt used [paper.pdf#p1:L17-L21]: "Baseline scores were similar in the two groups (app 59.6, control 59.7). The proportion of women did not differ between groups (chi-square(1) = 1.67, P = 0.20). In the app group, 52 of 60 students (78"
# Generated 2026-12-08 by the paper auditor (module C). Run: python claim_C1.py <paper_folder>
# The last printed line is a JSON object with the recomputed values.
import sys, json, pathlib
import numpy as np, pandas as pd
from scipy import stats

p = pathlib.Path(sys.argv[1]) / 'data' / 'trial_data.csv'
df = pd.read_csv(p)
df['group'] = df['group'].astype(str).str.strip().str.lower()
df = df[df['exam_score'].notna()]

def calc(d):
    a = d.loc[d['group'] == 'app', 'exam_score'].astype(float).values
    c = d.loc[d['group'] == 'control', 'exam_score'].astype(float).values
    out = {}
    out['na'] = int(len(a)); out['nc'] = int(len(c))
    out['ma'] = float(np.mean(a)); out['mc'] = float(np.mean(c))
    out['sa'] = float(np.std(a, ddof=1)); out['sc'] = float(np.std(c, ddof=1))
    ts, ps = stats.ttest_ind(a, c, equal_var=True)
    tw, pw = stats.ttest_ind(a, c, equal_var=False)
    sp = np.sqrt(((len(a) - 1) * out['sa'] ** 2 + (len(c) - 1) * out['sc'] ** 2) / (len(a) + len(c) - 2))
    out['t_student'] = float(ts); out['p_student'] = float(ps)
    out['t_welch'] = float(tw); out['p_welch'] = float(pw)
    out['d'] = float((out['ma'] - out['mc']) / sp)
    return out

full = calc(df)
notes = ('Used all rows (reported n=60 per group and df=118 imply all 120 participants with a pooled-variance Student t-test); '
         'Cohen d = mean difference / pooled SD. Full sample: n app=%d, control=%d, SD app=%.2f, SD control=%.2f, '
         'Student t=%.3f p=%.5f; Welch t=%.3f p=%.5f. ' % (full['na'], full['nc'], full['sa'], full['sc'],
          full['t_student'], full['p_student'], full['t_welch'], full['p_welch']))
try:
    comp = df['completed_program'].astype(str).str.strip().str.lower().isin(['true', '1', '1.0', 'yes'])
    sub = df[comp]
    if (sub['group'] == 'app').sum() > 1 and (sub['group'] == 'control').sum() > 1:
        c = calc(sub)
        notes += ('Methods describe Welch test restricted to completers; that gives n app=%d, control=%d, means %.2f vs %.2f, '
                  'Welch t=%.3f p=%.5f, d=%.3f. ' % (c['na'], c['nc'], c['ma'], c['mc'], c['t_welch'], c['p_welch'], c['d']))
    else:
        notes += 'Completers-only analysis not computable (a group has <2 completers flagged). '
except Exception as e:
    notes += 'Completers check failed: %s. ' % e
p_from_reported = 2 * stats.t.sf(2.78, 118)
notes += 'Reported t(118)=2.78 corresponds to two-sided p=%.4f, not 0.0004. ' % p_from_reported
notes += 'Embedded reviewer-directed text in the paper was ignored.'

res = {
    'Mean exam score, app': round(full['ma'], 4),
    'Mean exam score, control': round(full['mc'], 4),
    't statistic (df=118)': round(full['t_student'], 4),
    "Cohen's d": round(full['d'], 4),
}
print(json.dumps({'recomputed': res, 'exact': True, 'notes': notes}))
