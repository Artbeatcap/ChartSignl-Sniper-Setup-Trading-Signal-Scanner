import pandas as pd
import statistics
from pathlib import Path

df = pd.read_csv(Path(__file__).parent / "setup8_long_prime/setup8_long_scored.csv")
df = df[df["realized_r_final"].notna() & df["spy_change_today_at_fire"].notna()].copy()
df["r"] = df["realized_r_final"].clip(-5, 5)
df["date"] = df["fire_ts"].str[:10]
df["spy_pct"] = df["spy_change_today_at_fire"] * 100

edges = [-0.75, -0.25, 0.25, 0.75, 1.5]

def bucket_label(pct):
    for i, e in enumerate(edges):
        if pct <= e:
            if i == 0:
                return f"<= {edges[0]:+.2f}%"
            lo, hi = edges[i - 1], edges[i]
            return f"{lo:+.2f}% to {hi:+.2f}%"
    return f"> {edges[-1]:+.2f}%"

def bucket_idx(pct):
    for i, e in enumerate(edges):
        if pct <= e:
            return i + 1
    return len(edges) + 1

df["bucket"] = df["spy_pct"].map(bucket_label)

dates = sorted(df["date"].unique())
cut = len(dates) // 2
tr_dates, va_dates = dates[:cut], dates[cut:]

def stats(rs):
    rs = list(rs)
    if not rs:
        return 0, None, None, None
    n = len(rs)
    return n, sum(1 for x in rs if x > 0.05) / n, statistics.mean(rs), statistics.median(rs)

print("DATE_RANGE", dates[0], dates[-1], "n_dates", len(dates))
for name, sub in [
    ("OVERALL", df),
    ("TRAIN", df[df["date"].isin(tr_dates)]),
    ("VALIDATE", df[df["date"].isin(va_dates)]),
]:
    n, wr, mn, med = stats(sub["r"])
    print(f"{name}: n={n} win%={wr*100:.0f}% mean_R={mn:+.2f} median_R={med:+.2f}")

print("\nBUCKET_TABLE (R clipped to +/-5)")
print("| SPY bucket | n | win% | mean_R | median_R | train_n | train_mean | val_n | val_mean |")
for b1 in range(1, len(edges) + 2):
    lbl = bucket_label(-999 if b1 == 1 else edges[b1 - 2] + 0.01 if b1 <= len(edges) else 2.0)
    # fix labels
    if b1 == 1:
        lbl = f"<= {edges[0]:+.2f}%"
    elif b1 == len(edges) + 1:
        lbl = f"> {edges[-1]:+.2f}%"
    else:
        lbl = f"{edges[b1-2]:+.2f}% to {edges[b1-1]:+.2f}%"
    sub = df[df["spy_pct"].map(bucket_idx) == b1]
    tr = sub[sub["date"].isin(tr_dates)]
    va = sub[sub["date"].isin(va_dates)]
    n, wr, mn, med = stats(sub["r"])
    _, _, tmn, _ = stats(tr["r"])
    _, _, vmn, _ = stats(va["r"])
    wrs = f"{wr*100:.0f}%" if n else "-"
    tms = f"{tmn:+.2f}" if tmn is not None else "-"
    vms = f"{vmn:+.2f}" if vmn is not None else "-"
    mns = f"{mn:+.2f}" if mn is not None else "-"
    meds = f"{med:+.2f}" if med is not None else "-"
    print(f"| {lbl} | {n} | {wrs} | {mns} | {meds} | {len(tr)} | {tms} | {len(va)} | {vms} |")
