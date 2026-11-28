"""Earnings calendar: Yahoo's large-cap list, completed with tastytrade's next report date for the
names the app tracks, so a tracked name shows even when Yahoo's list leaves it out or has not
loaded. Dates, timing and EPS only; nothing here estimates a move.
"""

from __future__ import annotations

import math

import pandas as pd

ET = "America/New_York"
TIMING = {"BMO": "Before open", "BTO": "Before open", "AMC": "After close"}  # tastytrade says BTO
COLUMNS = [
    "symbol",
    "company",
    "market_cap",
    "date",
    "timing",
    "eps_estimate",
    "eps_actual",
    "surprise",
    "tracked",
    "ivx",
    "iv_rank",
]


def calendar(listed: pd.DataFrame, metrics: pd.DataFrame, tracked: list[str]) -> pd.DataFrame:
    """One row per report, `date` the New York calendar date. `listed` is the stored
    earnings_calendar; `metrics` the latest tastytrade market_metrics row per symbol, which adds
    the date for tracked names Yahoo does not list, and IVx and IV rank for every name it covers.
    In date order; within a date tracked names first, then by market cap."""
    frames = []
    if listed is not None and not listed.empty:
        local = pd.to_datetime(listed["time"], utc=True).dt.tz_convert(ET).dt.tz_localize(None)
        frames.append(listed.assign(date=local.dt.normalize()))
    m = metrics if metrics is not None and not metrics.empty else pd.DataFrame()
    if not m.empty:
        m = m.drop_duplicates("symbol", keep="last")
        listed_syms = set(frames[0]["symbol"]) if frames else set()
        extra = m[
            m["symbol"].isin(tracked) & m["earnings_date"].notna() & ~m["symbol"].isin(listed_syms)
        ]
        if not extra.empty:
            frames.append(
                pd.DataFrame(
                    {
                        "symbol": extra["symbol"],
                        "company": "",
                        "market_cap": math.nan,
                        "date": pd.to_datetime(extra["earnings_date"]).dt.normalize(),
                        "timing": extra["earnings_time"].fillna("").astype(str),
                        "eps_estimate": math.nan,
                        "eps_actual": math.nan,
                        "surprise": math.nan,
                    }
                )
            )
    if not frames:
        return pd.DataFrame(columns=COLUMNS)
    out = pd.concat(frames, ignore_index=True)
    out["timing"] = out["timing"].map(lambda t: TIMING.get(str(t).upper(), ""))
    out["tracked"] = out["symbol"].isin(tracked)
    if not m.empty:
        out = out.merge(m[["symbol", "ivx", "iv_rank"]], on="symbol", how="left")
    else:
        out["ivx"] = out["iv_rank"] = math.nan
    return (
        out[COLUMNS]
        .sort_values(["date", "tracked", "market_cap"], ascending=[True, False, False])
        .reset_index(drop=True)
    )


def window(
    cal: pd.DataFrame, today: pd.Timestamp, upcoming: bool, days: int, per_day: int
) -> pd.DataFrame:
    """Upcoming: today through `days` ahead, soonest first. Reported: the `days` before today,
    latest first. Each date keeps its tracked names and the `per_day` largest of the rest."""
    today = pd.Timestamp(today).normalize()
    if upcoming:
        rows = cal[(cal["date"] >= today) & (cal["date"] <= today + pd.Timedelta(days=days))]
    else:
        rows = cal[(cal["date"] < today) & (cal["date"] >= today - pd.Timedelta(days=days))]
    rank = rows[~rows["tracked"]].groupby("date").cumcount()  # 0 for each date's largest
    rows = rows[rows["tracked"] | rank.reindex(rows.index).lt(per_day)]
    return rows.sort_values("date", ascending=upcoming, kind="stable").reset_index(drop=True)
