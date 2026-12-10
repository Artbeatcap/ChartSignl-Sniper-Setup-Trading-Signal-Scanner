import pandas as pd
from pathlib import Path

df = pd.read_csv(Path(__file__).parent / "setup8_long_prime/setup8_long_scored.csv")
r = df["realized_r_final"].dropna()
trim = r[r.abs() <= 5]
print("raw mean", r.mean(), "median", r.median(), "n", len(r))
print("trim |R|<=5 mean", trim.mean(), "median", trim.median(), "n", len(trim))
print("pct excluded", (r.abs() > 5).mean())
