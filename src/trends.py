"""Descriptive coaching signals from stored, additive event aggregates."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class MetricRule:
    label: str
    numerator: str
    denominator: str
    minimum: int
    change: float
    percentage: bool = True


# Minimums apply to BOTH periods; changes are coaching cutoffs, not significance tests.
RULES = (
    MetricRule("SP", "single_made", "single_attempts", 10, 0.05),
    MetricRule("MP", "multi_made", "multi_attempts", 15, 0.10),
    MetricRule("Strike", "strikes", "strike_attempts", 30, 0.05),
    MetricRule("Team average", "team_score_total", "team_games", 3, 10, False),
    MetricRule("Baker average", "baker_points", "baker_frames", 10, 1, False),
)


@dataclass(frozen=True)
class MetricChange:
    rule: MetricRule
    recent: float
    earlier: float
    numerator: int
    denominator: int

    @property
    def delta(self) -> float:
        return self.recent - self.earlier

    def describe(self) -> str:
        if self.rule.percentage:
            return (
                f"{self.rule.label} **{self.recent:.2%}** ({self.numerator}/{self.denominator}), "
                f"{self.delta * 100:+.2f} pp vs. **{self.earlier:.2%}** earlier"
            )
        unit = "games" if self.rule.denominator == "team_games" else "frames"
        return (
            f"{self.rule.label} {self.recent:.2f} ({self.denominator} {unit}), "
            f"{self.delta:+.2f} vs. {self.earlier:.2f} earlier"
        )


@dataclass(frozen=True)
class AthleteTrend:
    athlete: str
    events: tuple[str, ...]
    changes: tuple[MetricChange, ...]

    @property
    def strength(self) -> float:
        return sum(abs(change.delta) / change.rule.change for change in self.changes)


@dataclass
class TrendSummary:
    improving: list[AthleteTrend]
    declining: list[AthleteTrend]
    evaluated: int = 0
    insufficient: int = 0
    undated_events: int = 0


def build_trends(
    rows: pd.DataFrame,
    selected_events: tuple[str, ...] = (),
    limit: int = 5,
) -> TrendSummary:
    """Use each athlete's last three dated events versus all earlier dated events.

    A selected event limits history to its date, not to that event alone. With
    multiple selections the latest selected date is used. Only athletes present
    in the selected events are considered. Input is already team-filtered.
    """
    result = TrendSummary([], [])
    if rows.empty:
        return result
    data = rows.copy()
    data = data.dropna(subset=["athlete", "event"])
    data["_date"] = pd.to_datetime(data["event_date"], errors="coerce", format="mixed", utc=True)
    data["_date"] = data["_date"].dt.tz_convert(None).dt.normalize()
    dates = data.groupby("event")["_date"].min()
    result.undated_events = int(dates.isna().sum())
    data["_date"] = data["event"].map(dates)
    if selected_events:
        selected = data[data["event"].isin(selected_events)]
        athletes = selected["athlete"].unique()
        cutoff = selected["_date"].max()
        data = data[data["athlete"].isin(athletes)]
        if pd.isna(cutoff):
            result.insufficient = len(athletes)
            return result
        data = data[data["_date"].isna() | (data["_date"] <= cutoff)]
    columns = list(dict.fromkeys(c for rule in RULES for c in (rule.numerator, rule.denominator)))
    for column in columns:
        data[column] = pd.to_numeric(data[column], errors="coerce").fillna(0) if column in data else 0
    # Consolidate event rows across files before selecting the last three tournaments.
    grouped = data.groupby(["athlete", "event", "_date"], dropna=False)[columns].sum().reset_index()
    for athlete, history in grouped.groupby("athlete", sort=True):
        history = history.dropna(subset=["_date"])
        history = history[history[[r.denominator for r in RULES]].sum(axis=1) > 0]
        history = history.sort_values(["_date", "event"])
        if len(history) < 4:
            result.insufficient += 1
            continue
        recent, earlier = history.tail(3), history.iloc[:-3]
        changes: list[MetricChange] = []
        eligible = False
        for rule in RULES:
            attempts = int(recent[rule.denominator].sum())
            baseline_attempts = int(earlier[rule.denominator].sum())
            if (
                attempts < rule.minimum or baseline_attempts < rule.minimum
                or (recent[rule.denominator] > 0).sum() < 2
            ):
                continue
            eligible = True
            made = int(recent[rule.numerator].sum())
            change = MetricChange(rule, made / attempts, earlier[rule.numerator].sum() / baseline_attempts, made, attempts)
            if abs(change.delta) + 1e-12 >= rule.change:
                changes.append(change)
        if not eligible:
            result.insufficient += 1
            continue
        result.evaluated += 1
        rising = sum(change.delta > 0 for change in changes)
        falling = len(changes) - rising
        if rising == falling:
            continue
        positive = rising > falling
        target = result.improving if positive else result.declining
        # Retain opposing changes for context, but put the majority direction first.
        ordered = tuple(sorted(
            changes,
            key=lambda c: ((c.delta > 0) != positive, -abs(c.delta) / c.rule.change),
        ))
        target.append(AthleteTrend(str(athlete), tuple(recent["event"].astype(str)), ordered))
    for items in (result.improving, result.declining):
        items.sort(key=lambda item: (-item.strength, item.athlete.casefold()))
        del items[max(0, limit):]
    return result
