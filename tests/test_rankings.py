from io import BytesIO

import pandas as pd
from openpyxl import load_workbook

from src.rankings import add_summary_rankings
from src.report import build_summary_workbook
from src.summary_grid import build_summary_grid


def row(name, made, attempts, event="Event A"):
    return dict(athlete=name, event=event, single_made=made, single_attempts=attempts,
                multi_made=made, multi_attempts=attempts, strikes=made, strike_attempts=attempts)


def summary(names):
    return pd.DataFrame({"Name": names, "Single-Pin %": [0.5] * len(names),
                         "Multi-Pin %": [0.5] * len(names), "Strike %": [0.5] * len(names)})


def test_ranks_follow_each_percentage_and_ties_share_competition_rank():
    data = pd.DataFrame([row("Alex", 9, 10), row("Blake", 18, 20), row("Casey", 8, 10)])
    result = add_summary_rankings(summary(["Alex", "Blake", "Casey", "Total"]), data)
    for pct in ["Single-Pin %", "Multi-Pin %", "Strike %"]:
        rank = pct.replace(" %", " Rank")
        assert result.columns.get_loc(rank) == result.columns.get_loc(pct) + 1
        assert result[rank].iloc[:3].tolist() == [1, 1, 3]
        assert pd.isna(result[rank].iloc[3])


def test_uses_weighted_counts_not_rounded_or_displayed_percentages():
    data = pd.DataFrame([row("Alex", 1, 1), row("Alex", 0, 9, "Event B"), row("Blake", 4, 10)])
    result = add_summary_rankings(summary(["Alex", "Blake"]), data)
    assert result["Single-Pin Rank"].tolist() == [2, 1]


def test_no_attempts_are_unranked_but_zero_makes_are_ranked():
    data = pd.DataFrame([row("Alex", 0, 0), row("Blake", 0, 10), row("Casey", 1, 1)])
    result = add_summary_rankings(summary(["Alex", "Blake", "Casey"]), data)
    assert pd.isna(result["Single-Pin Rank"].iloc[0])
    assert result["Single-Pin Rank"].iloc[1:].tolist() == [2, 1]


def test_individual_event_rows_rank_against_all_teammates_at_that_event():
    data = pd.DataFrame([row("Alex", 8, 10), row("Blake", 9, 10),
                         row("Alex", 9, 10, "Event B"), row("Blake", 8, 10, "Event B")])
    result = add_summary_rankings(summary(["Event B", "Event A", "Total"]), data, athlete="Alex")
    assert result["Single-Pin Rank"].iloc[:2].tolist() == [1, 2]
    assert pd.isna(result["Single-Pin Rank"].iloc[2])


def test_only_supplied_scope_is_used_and_inputs_are_unchanged():
    data = pd.DataFrame([row("Alex", 8, 10), row("Blake", 9, 10, "Event B")])
    original = data.copy(deep=True)
    view = summary(["Alex", "Total"])
    result = add_summary_rankings(view, data[data.event == "Event A"])
    assert result["Single-Pin Rank"].iloc[0] == 1
    assert "Single-Pin Rank" not in view
    pd.testing.assert_frame_equal(data, original)
    assert add_summary_rankings(summary([]), data).empty
    assert add_summary_rankings(view, data.iloc[:0])["Single-Pin Rank"].isna().all()


def test_ranks_render_as_numbers_and_export_beside_percentages():
    ranked = add_summary_rankings(summary(["Alex", "Total"]), pd.DataFrame([row("Alex", 9, 10)]))
    rows, options = build_summary_grid(ranked, (0.9, 0.8))
    assert rows["SP Rank"].iloc[0] == 1
    columns = {c["field"]: c for c in options["columnDefs"]}
    assert columns["SP Rank"]["cellDataType"] == "number"
    assert columns["SP Rank"]["width"] == 58
    assert options["pinnedBottomRowData"][0]["SP Rank"] is None
    ws = load_workbook(BytesIO(build_summary_workbook(ranked, "Men", "Event A"))).active
    headers = [c.value for c in ws[3]]
    assert headers[headers.index("SP %") + 1] == "SP Rank"
    index = headers.index("SP Rank") + 1
    assert ws.cell(4, index).value == 1
    assert ws.cell(5, index).value is None


def full_summary(names):
    view = summary(names)
    view["Baker Avg"] = 18.0
    view["Average"] = 200.0
    return view


def composite_data():
    data = pd.DataFrame([row("Alex", 9, 10), row("Blake", 8, 10), row("Casey", 7, 10)])
    data["multi_made"] = [6, 10, 8]
    data["team_games"] = 3
    data["team_score_total"] = [600, 630, 570]
    data["baker_points"] = 180
    data["baker_frames"] = 10
    return data


def test_overall_rank_uses_rank_sum_lowest_first_and_adds_average_rank():
    ranked = add_summary_rankings(full_summary(["Alex", "Blake", "Casey", "Total"]), composite_data())
    assert ranked.columns[0] == "Overall Rank"
    assert ranked.columns[-1] == "Average Rank"
    assert ranked["Average Rank"].iloc[:3].tolist() == [2, 1, 3]
    # Baker ranks all tie at 1: sums Alex=8, Blake=7, Casey=12.
    assert ranked["Overall Rank"].iloc[:3].tolist() == [2, 1, 3]
    assert pd.isna(ranked["Overall Rank"].iloc[3])
    rows, options = build_summary_grid(ranked, (0.9, 0.8))
    definitions = {c["field"]: c for c in options["columnDefs"]}
    assert definitions["Overall Rank"]["pinned"] == "left"
    assert definitions["Overall Rank"]["headerName"] == "Rank"
    assert "AVG Rank" in rows
    ws = load_workbook(BytesIO(build_summary_workbook(ranked, "Men", "Event A"))).active
    assert ws.cell(3, 1).value == "Rank"
    assert ws.cell(4, 1).value == 2
    assert ws.cell(3, ws.max_column).value == "AVG Rank"


def test_composite_ties_and_missing_average():
    data = composite_data()
    data["multi_made"] = [8, 9, 7]
    data["team_score_total"] = [600, 630, 570]
    ranked = add_summary_rankings(full_summary(["Alex", "Blake", "Casey"]), data)
    assert ranked["Overall Rank"].tolist() == [1, 1, 3]
    data.loc[0, "team_games"] = 0
    data.loc[0, "team_score_total"] = 0
    ranked = add_summary_rankings(full_summary(["Alex", "Blake", "Casey"]), data)
    assert pd.isna(ranked["Average Rank"].iloc[0])
    assert pd.isna(ranked["Overall Rank"].iloc[0])
    assert ranked["Overall Rank"].iloc[1:].tolist() == [1, 2]


def test_individual_overall_rank_is_against_full_event_peers_not_visible_rows():
    data = composite_data()
    ranked = add_summary_rankings(full_summary(["Event A", "Total"]), data, athlete="Alex")
    assert ranked["Overall Rank"].iloc[0] == 2
    assert pd.isna(ranked["Overall Rank"].iloc[1])


def test_average_rank_uses_game_weighted_average():
    data = pd.DataFrame([row("Alex", 9, 10), row("Alex", 9, 10, "Event B"), row("Blake", 9, 10)])
    data["team_games"] = [3, 1, 3]
    data["team_score_total"] = [600, 100, 540]
    ranked = add_summary_rankings(full_summary(["Alex", "Blake"]), data)
    assert ranked["Average Rank"].tolist() == [2, 1]


def test_empty_summary_has_blank_composite_and_average_ranks():
    ranked = add_summary_rankings(full_summary(["Alex", "Total"]), composite_data().iloc[:0])
    assert ranked["Overall Rank"].isna().all()
    assert ranked["Average Rank"].isna().all()
    assert ranked["Baker Avg Rank"].isna().all()


def test_baker_rank_changes_overall_rank_and_exports_after_average():
    data = composite_data()
    data["baker_points"] = [200, 160, 180]
    ranked = add_summary_rankings(full_summary(["Alex", "Blake", "Casey", "Total"]), data)
    assert ranked["Baker Avg Rank"].iloc[:3].tolist() == [1, 3, 2]
    assert ranked["Overall Rank"].iloc[:3].tolist() == [1, 2, 3]
    assert pd.isna(ranked["Baker Avg Rank"].iloc[3])
    assert ranked.columns.get_loc("Baker Avg Rank") == ranked.columns.get_loc("Baker Avg") + 1
    rows, options = build_summary_grid(ranked, (0.9, 0.8))
    assert rows["BKR Rank"].tolist() == [1, 3, 2]
    assert options["pinnedBottomRowData"][0]["BKR Rank"] is None
    ws = load_workbook(BytesIO(build_summary_workbook(ranked, "Men", "Event A"))).active
    headers = [c.value for c in ws[3]]
    assert headers[headers.index("BKR Avg") + 1] == "BKR Rank"


def test_baker_rank_uses_weighted_points_and_excludes_zero_frames():
    data = pd.DataFrame([row("Alex", 9, 10), row("Alex", 9, 10, "Event B"),
                         row("Blake", 9, 10), row("Casey", 9, 10)])
    data["baker_points"] = [20, 140, 180, 0]
    data["baker_frames"] = [1, 9, 10, 0]
    data["team_games"] = 1
    data["team_score_total"] = 200
    ranked = add_summary_rankings(full_summary(["Alex", "Blake", "Casey"]), data)
    assert ranked["Baker Avg Rank"].iloc[:2].tolist() == [2, 1]
    assert pd.isna(ranked["Baker Avg Rank"].iloc[2])
    assert pd.isna(ranked["Overall Rank"].iloc[2])
