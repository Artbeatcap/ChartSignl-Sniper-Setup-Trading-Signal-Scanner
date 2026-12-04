#!/usr/bin/env python3
import pandas as pd

df = pd.read_csv("analysis/six_month_with_spy.csv")
spy = df["spy_change_today_at_fire"]
print("spy non-null", spy.notna().sum(), "/", len(df))
print("sample", df[["ticker", "spy_prior_close", "spy_at_fire", "spy_change_today_at_fire"]].dropna(how="all").head(3))
