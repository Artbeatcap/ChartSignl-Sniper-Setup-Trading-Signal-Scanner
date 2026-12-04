import pandas as pd
from pathlib import Path

df = pd.read_csv(Path(__file__).parent / "setup8_long_prime/setup8_long_scored.csv")
r = df["realized_r_final"].dropna()
print("n", len(r))
print(r.describe())
top = df.nlargest(10, "realized_r_final")
print(top[["ticker", "fire_ts", "entry", "stop", "target", "realized_r_final", "outcome", "triggered"]].to_string())
print("median abs risk", (df["entry"] - df["stop"]).abs().median())
print("pct risk < 0.05", ((df["entry"] - df["stop"]).abs() < 0.05).mean())
