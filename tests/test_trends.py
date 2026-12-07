import pandas as pd
import pytest

from src.trends import build_trends


def events(name="Alex", **overrides):
    rows = []
    for i in range(4):
        row = dict(athlete=name, event=f"Event {i}", event_date=f"2026-{i + 1:02d}-01",
                   single_made=5 if i == 0 else 9, single_attempts=10)
        row.update(overrides)
        rows.append(row)
    return rows


def test_weighted_recent_values_and_nonoverlapping_baseline():
    rows = events()
    rows[1].update(single_made=1, single_attempts=1)
    result = build_trends(pd.DataFrame(rows))
    change = result.improving[0].changes[0]
    assert change.recent == pytest.approx(19 / 21)
    assert change.earlier == 0.5
    assert change.denominator == 21
    assert result.improving[0].events == ("Event 1", "Event 2", "Event 3")
    assert "pp" in change.describe()
    assert "**90.48%**" in change.describe()
    assert "**50.00%**" in change.describe()
    assert "**19/21**" not in change.describe()


def test_orders_by_dates_not_names_and_combines_files_per_event():
    rows = events()
    rows[0]["event"] = "ZZ first"
    rows.append(dict(rows[3]))
    result = build_trends(pd.DataFrame(rows[::-1]))
    assert result.improving[0].changes[0].denominator == 40
    assert "ZZ first" not in result.improving[0].events


def test_requires_history_samples_and_two_recent_events_for_metric():
    assert build_trends(pd.DataFrame(events()[:3])).insufficient == 1
    assert not build_trends(pd.DataFrame(events(single_attempts=2))).improving
    rows = events()
    rows[1].update(single_made=0, single_attempts=0)
    rows[2].update(single_made=0, single_attempts=0)
    # Other metrics keep these events in the athlete's tournament history.
    for row in rows:
        row.update(strikes=5, strike_attempts=10)
    assert not build_trends(pd.DataFrame(rows)).improving


def test_tied_directions_are_omitted():
    rows = events()
    for i, row in enumerate(rows):
        row.update(strikes=25 if i == 0 else 10, strike_attempts=30)
    result = build_trends(pd.DataFrame(rows))
    assert result.evaluated == 1
    assert not result.improving
    assert not result.declining


@pytest.mark.parametrize("heating", [True, False])
def test_majority_direction_wins_even_when_opposing_change_is_larger(heating):
    rows = events()
    for i, row in enumerate(rows):
        row.update(single_made=(5 if i == 0 else 6) if heating else (9 if i == 0 else 8),
                   strikes=(30 if i == 0 else 0) if heating else (0 if i == 0 else 30),
                   strike_attempts=30,
                   team_score_total=(540 if i == 0 else 600) if heating else (600 if i == 0 else 540),
                   team_games=3)
    result = build_trends(pd.DataFrame(rows))
    winners = result.improving if heating else result.declining
    losers = result.declining if heating else result.improving
    assert len(winners) == 1
    assert not losers
    assert len(winners[0].changes) == 3
    assert sum((change.delta > 0) == heating for change in winners[0].changes) == 2
    assert winners[0].changes[-1].rule.label == "Strike"


def test_selected_events_use_history_but_exclude_future_and_other_athletes():
    rows = events()
    rows.append(dict(rows[-1], event="Future", event_date="2026-05-01", single_made=0))
    rows += [dict(row, athlete="Not attending", event="Other " + row["event"]) for row in events()]
    result = build_trends(pd.DataFrame(rows), ("Event 3",))
    assert result.evaluated == 1
    assert result.improving[0].events == ("Event 1", "Event 2", "Event 3")
    assert result.improving[0].changes[0].recent == 0.9


def test_invalid_dates_and_empty_input_are_safe():
    assert not build_trends(pd.DataFrame()).improving
    rows = events()
    rows[-1]["event_date"] = "not a date"
    result = build_trends(pd.DataFrame(rows))
    assert result.undated_events == 1
    assert result.insufficient == 1
    assert not result.improving
    assert not build_trends(pd.DataFrame(rows), ("Event 3",)).improving


def test_team_and_baker_averages_are_weighted_and_counts_visible():
    rows = events(single_made=9)
    for i, row in enumerate(rows):
        row.update(team_score_total=540 if i == 0 else 630, team_games=3,
                   baker_points=150 if i == 0 else 180, baker_frames=10)
    result = build_trends(pd.DataFrame(rows))
    changes = {c.rule.label: c for c in result.improving[0].changes}
    assert changes["Team average"].recent == 210
    assert changes["Baker average"].delta == 3
    assert "9 games" in changes["Team average"].describe()
    assert "30 frames" in changes["Baker average"].describe()


def test_limits_lists_and_does_not_modify_input():
    data = pd.DataFrame([row for name in ["Zoe", "Alex", "Blake"] for row in events(name)])
    original = data.copy(deep=True)
    result = build_trends(data, limit=2)
    assert [item.athlete for item in result.improving] == ["Alex", "Blake"]
    pd.testing.assert_frame_equal(data, original)
