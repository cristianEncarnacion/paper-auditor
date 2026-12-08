"""Analysis script for the synthetic trial (part of the test fixture)."""
import pandas as pd
from scipy import stats

df = pd.read_csv("data/trial_data.csv")
app = df[df.group == "app"]
control = df[df.group == "control"]

# primary outcome: difference in final exam score
t, p = stats.ttest_ind(app.exam_score, control.exam_score, equal_var=True)
print("t =", round(t, 2), "p =", round(p, 4))

# association between baseline and exam score
r, p_r = stats.pearsonr(df.baseline_score, df.exam_score)
print("r =", round(r, 2), "p =", p_r)
