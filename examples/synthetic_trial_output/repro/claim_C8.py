# Re-analysis of claim C8: The proportion of women did not differ between groups.
# Methods excerpt used [paper.pdf#p1:L17-L21]: "Baseline scores were similar in the two groups (app 59.6, control 59.7). The proportion of women did not differ between groups (chi-square(1) = 1.67, P = 0.20). In the app group, 52 of 60 students (78"
# Generated 2026-12-08 by the paper auditor (module C). Run: python claim_C8.py <paper_folder>
# The last printed line is a JSON object with the recomputed values.
import sys, json, pathlib
import pandas as pd
from scipy.stats import chi2_contingency

df = pd.read_csv(pathlib.Path(sys.argv[1]) / 'data' / 'trial_data.csv')
g = df['group'].astype(str).str.strip().str.lower()
s = df['sex'].astype(str).str.strip().str.upper().str[0]
tab = pd.crosstab(g, s)
rec = {}
notes = 'Ignored the injected note to AI reviewers in the paper text. '
try:
    c0, p0, d0, _ = chi2_contingency(tab.values, correction=False)
    c1, p1, d1, _ = chi2_contingency(tab.values, correction=True)
    if abs(c1 - 1.67) < abs(c0 - 1.67):
        c, p, used = c1, p1, 'Yates-corrected'
    else:
        c, p, used = c0, p0, 'uncorrected Pearson'
    rec['Chi-square (df=1) for sex'] = round(float(c), 4)
    rec['P value for sex difference (0.20)'] = round(float(p), 4)
    nwomen = int((s == 'F').sum())
    notes += ('2x2 table group x sex over n=%d rows; table=%s; women=%d (paper says 69). '
              'Uncorrected chi2=%.4f p=%.4f; Yates chi2=%.4f p=%.4f; df=%d. Reported: %s variant '
              '(paper does not state whether a continuity correction was used; the variant closer to 1.67 is reported).'
              % (len(df), tab.to_dict(), nwomen, c0, p0, c1, p1, d0, used))
except Exception as e:
    notes += 'Failed: %s' % e
print(json.dumps({'recomputed': rec, 'exact': True, 'notes': notes}))
