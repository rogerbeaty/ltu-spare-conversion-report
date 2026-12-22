"""Metric and composite rankings against the full filtered team."""
from __future__ import annotations

import pandas as pd


RANK_METRICS = (
    ("Single-Pin %", "single_made", "single_attempts"),
    ("Multi-Pin %", "multi_made", "multi_attempts"),
    ("Strike %", "strikes", "strike_attempts"),
    ("Baker Avg", "baker_points", "baker_frames"),
    ("Average", "team_score_total", "team_games"),
)


def add_summary_rankings(
    summary: pd.DataFrame,
    aggregates: pd.DataFrame,
    athlete: str | None = None,
) -> pd.DataFrame:
    """Rank weighted metrics and their five-rank sum within the team/event scope.

    Competition ranks use 1, 1, 3 for ties. In athlete mode, summary Names are
    event names and peers are ranked separately for each event. Totals and
    zero-attempt results have no rank. There is no minimum-attempt cutoff.
    """
    view = summary.copy()
    data = aggregates.copy()
    keys = ["event", "athlete"] if athlete is not None else ["athlete"]
    columns = list(dict.fromkeys(c for _, n, d in RANK_METRICS for c in (n, d)))
    for column in columns:
        data[column] = pd.to_numeric(data[column], errors="coerce").fillna(0) if column in data else 0
    grouped = data.groupby(keys)[columns].sum() if not data.empty else pd.DataFrame()
    peer_ranks = pd.DataFrame(index=grouped.index)

    def rank_values(values: pd.Series, ascending: bool) -> pd.Series:
        return (
            values.groupby(level="event").rank(method="min", ascending=ascending)
            if athlete is not None else values.rank(method="min", ascending=ascending)
        )

    def displayed_ranks(ranks: pd.Series) -> pd.Series:
        values = pd.Series(pd.NA, index=view.index, dtype="Int64")
        for index, name in view["Name"].items():
            if name != "Total":
                key = (name, athlete) if athlete is not None else name
                value = ranks.get(key)
                if pd.notna(value):
                    values.at[index] = int(value)
        return values

    for metric, numerator, denominator in RANK_METRICS:
        if metric not in view:
            continue
        rank_column = metric.replace(" %", "") + " Rank"
        ranks = pd.Series(dtype="float64")
        if not data.empty:
            rates = grouped[numerator] / grouped[denominator].where(grouped[denominator] > 0)
            ranks = rank_values(rates, ascending=False)
        peer_ranks[rank_column] = ranks
        view.insert(view.columns.get_loc(metric) + 1, rank_column, displayed_ranks(ranks))
    if len(peer_ranks.columns) == len(RANK_METRICS):
        ranks = pd.Series(dtype="float64")
        if not data.empty:
            sums = peer_ranks.sum(axis=1, min_count=len(RANK_METRICS))
            ranks = rank_values(sums, ascending=True)
        view.insert(0, "Overall Rank", displayed_ranks(ranks))
    return view
