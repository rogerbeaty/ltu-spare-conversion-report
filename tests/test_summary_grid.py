import pandas as pd
import ast
from pathlib import Path

from src.summary_grid import build_summary_grid, summary_container_width, summary_grid_css, summary_grid_height, summary_page_width_css


def test_expanded_report_width_only_changes_desktop_team_view():
    assert summary_page_width_css(expanded=False, athlete_detail=False) == ""
    assert summary_page_width_css(expanded=True, athlete_detail=True) == ""
    css = summary_page_width_css(expanded=True, athlete_detail=False)
    assert "@media (min-width: 769px)" in css
    assert "max-width: 98vw" in css
    assert "stMainBlockContainer" in css


def test_summary_width_button_uses_callback_and_session_preference():
    source = Path(__file__).resolve().parents[1] / "app.py"
    tree = ast.parse(source.read_text())
    button = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                  and isinstance(node.func, ast.Attribute) and node.func.attr == "button"
                  and any(k.arg == "key" and isinstance(k.value, ast.Constant)
                          and k.value.value == "toggle_summary_width" for k in node.keywords))
    callback = next(k.value for k in button.keywords if k.arg == "on_click")
    assert callback.id == "_toggle_summary_width"
    assert "Collapse width" in ast.unparse(button)
    assert "Expand width" in ast.unparse(button)


def test_summary_width_control_and_its_column_are_hidden_on_mobile():
    source = (Path(__file__).resolve().parents[1] / "app.py").read_text()
    mobile_css = source.split("@media (max-width: 768px) {", 1)[1].split(".block-container", 1)[0]
    assert ".st-key-toggle_summary_width" in mobile_css
    assert '[data-testid="stColumn"]:has(.st-key-toggle_summary_width)' in mobile_css
    assert "display: none !important" in mobile_css


def test_summary_component_reserves_explicit_height_for_all_rows():
    source = Path(__file__).resolve().parents[1] / "app.py"
    calls = [node for node in ast.walk(ast.parse(source.read_text()))
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
             and node.func.id == "AgGrid"]
    call = next(node for node in calls if node.args and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "summary_grid")
    height = next(keyword.value for keyword in call.keywords if keyword.arg == "height")
    assert isinstance(height, ast.Call) and height.func.id == "summary_grid_height"
    assert [arg.id for arg in height.args] == ["summary_grid", "summary_grid_options"]


def test_summary_height_includes_every_row_total_header_and_scrollbar():
    for count in (1, 2, 18, 40):
        data = pd.DataFrame([{"Name": f"Athlete {i}"} for i in range(count)] + [{"Name": "Total"}])
        rows, options = build_summary_grid(data, (0.9, 0.8))
        assert summary_grid_height(rows, options) == 40 + (count + 1) * 35 + 24
        assert options["domLayout"] == "normal"
    rows, options = build_summary_grid(pd.DataFrame([{"Name": "Alex"}]), (0.9, 0.8))
    assert summary_grid_height(rows, options) == 40 + 35 + 24


def test_athlete_container_fits_columns_while_team_summary_remains_full_width():
    summary = pd.DataFrame([{"Name": "2026 WHAC 1", "Single-Pin %": 0.9, "Average": 200.25}])
    _, options = build_summary_grid(summary, (0.9, 0.8))
    assert summary_container_width(options, athlete_detail=False) == "stretch"
    assert summary_container_width(options, athlete_detail=True) == 200 + 76 + 76 + 2
    assert options["domLayout"] == "normal"
    summary["Game 1"] = 210
    _, with_games = build_summary_grid(summary, (0.9, 0.8))
    assert summary_container_width(with_games, athlete_detail=True) == 200 + 76 + 76 + 58 + 2


def test_short_athlete_summary_removes_minimum_body_gap_without_fixed_height():
    selector = ".ag-layout-auto-height .ag-center-cols-viewport, .ag-layout-auto-height .ag-center-cols-container"
    styles = summary_grid_css(athlete_detail=True)
    assert styles[selector] == {"min-height": "0 !important"}
    assert selector not in summary_grid_css(athlete_detail=False)
    assert all("height" not in value for value in styles.values())
    for count in (1, 2, 20):
        data = pd.DataFrame([{"Name": f"Event {i}"} for i in range(count)] + [{"Name": "Total"}])
        rows, options = build_summary_grid(data, (0.9, 0.8))
        assert len(rows) == count
        assert options["domLayout"] == "normal"
        assert options["pinnedBottomRowData"][0]["Name"] == "Total"


def test_total_is_separate_from_sortable_rows():
    summary = pd.DataFrame([
        {"Name": "Alex", "Single-Pin Made": 9, "Single-Pin %": 0.9},
        {"Name": "Blake", "Single-Pin Made": 2, "Single-Pin %": 0.5},
        {"Name": "Total", "Single-Pin Made": 11, "Single-Pin %": 11 / 14},
    ])
    rows, options = build_summary_grid(summary, (0.85, 0.75))
    assert rows.Name.tolist() == ["Alex", "Blake"]
    for column in ("Name", "SP Made", "SP %"):
        for ascending in (True, False):
            assert "Total" not in rows.sort_values(column, ascending=ascending).Name.tolist()
    assert options["pinnedBottomRowData"][0]["Name"] == "Total"
    assert options["pinnedBottomRowData"][0]["SP Made"] == 11
    assert abs(options["pinnedBottomRowData"][0]["SP %"] - 11 / 14) < 1e-9
    assert summary.Name.tolist() == ["Alex", "Blake", "Total"]


def test_grid_keeps_names_pinned_and_sorts_raw_numbers():
    summary = pd.DataFrame([
        {"Name": "Event 1", "Average": 200.25, "Game 1": 201, "Multi-Pin %": 0.8},
        {"Name": "Total", "Average": 200.25, "Game 1": None, "Multi-Pin %": 0.8},
    ])
    rows, options = build_summary_grid(summary, (0.9, 0.8))
    columns = {column["field"]: column for column in options["columnDefs"]}
    assert columns["Name"]["pinned"] == "left"
    assert columns["AVG"]["cellDataType"] == "number"
    assert rows.iloc[0]["MP %"] == 0.8
    assert options["pinnedBottomRowData"][0]["Game 1"] is None
    assert options["domLayout"] == "normal"
    assert options["defaultColDef"]["sortable"] is True


def test_summary_without_total_has_no_pinned_rows():
    rows, options = build_summary_grid(pd.DataFrame([{"Name": "Alex"}]), (0.9, 0.8))
    assert rows.Name.tolist() == ["Alex"]
    assert options["pinnedBottomRowData"] == []


def test_cut_line_tracks_eighth_displayed_row_after_sort_not_athlete_name():
    summary = pd.DataFrame([{"Name": f"Bowler {i}"} for i in range(10)])
    _, options = build_summary_grid(summary, (0.9, 0.8))
    style = options["getRowStyle"].js_code
    assert "p.node.rowIndex === 7" in style
    assert "p.node.rowPinned" in style
    assert "borderBottom:'3px solid" in style
    assert "Bowler" not in style
    assert "redrawRows" in options["onSortChanged"].js_code


def test_compact_widths_preserve_names_percentage_precision_and_wrapped_headers():
    summary = pd.DataFrame([{"Overall Rank": 1, "Name": "A long athlete name",
                             "Single-Pin Attempts": 1234, "Single-Pin %": 1.0,
                             "Single-Pin Rank": 1, "Average": 210.25}])
    _, options = build_summary_grid(summary, (0.9, 0.8))
    columns = {c["field"]: c for c in options["columnDefs"]}
    assert columns["Name"]["width"] == 200
    assert columns["SP Att"]["width"] == 58
    assert columns["SP Att"]["headerName"] == "SP\nAtt"
    assert columns["SP Rank"]["width"] == 58
    assert columns["Overall Rank"]["width"] == 70
    assert columns["SP %"]["width"] == columns["AVG"]["width"] == 76
    assert options["defaultColDef"]["wrapHeaderText"] is True
    assert "toFixed(2)" in columns["SP %"]["valueFormatter"].js_code


def test_single_pin_count_headers_use_two_lines_without_changing_data_keys():
    data = pd.DataFrame([{"Name": "Alex", "Single-Pin Made": 9, "Single-Pin Attempts": 10}])
    rows, options = build_summary_grid(data, (0.9, 0.8))
    columns = {c["field"]: c for c in options["columnDefs"]}
    for field, header in (("SP Made", "SP\nMade"), ("SP Att", "SP\nAtt")):
        assert columns[field]["headerName"] == header
        assert columns[field]["headerClass"] == "summary-two-line-header"
        assert columns[field]["width"] == 58
    assert rows["SP Made"].iloc[0] == 9
    assert rows["SP Att"].iloc[0] == 10


def test_all_multiword_headers_wrap_but_data_and_single_word_labels_do_not_change():
    data = pd.DataFrame([{"Overall Rank": 1, "Name": "Alex", "Multi-Pin Made": 8,
                         "Multi-Pin Attempts": 10, "Multi-Pin %": 0.8, "Strike Rank": 2,
                         "Strike Attempts": 30, "Baker Pts": 300, "Baker Avg": 18.5,
                         "Average": 210.0, "Average Rank": 3, "Game 1": 210}])
    rows, options = build_summary_grid(data, (0.9, 0.8))
    for column in options["columnDefs"]:
        field = column["field"]
        assert column["headerName"] == ("Rank" if field == "Overall Rank" else field.replace(" ", "\n", 1))
        if " " in field:
            assert column["headerClass"] == "summary-two-line-header"
    assert rows["MP %"].iloc[0] == 0.8
    assert rows["Game 1"].iloc[0] == 210


def test_rank_is_initial_sort_ascending_with_unranked_last_and_total_separate():
    data = pd.DataFrame([{"Name": "Unranked", "Overall Rank": None},
                         {"Name": "Second", "Overall Rank": 2},
                         {"Name": "First", "Overall Rank": 1},
                         {"Name": "Total", "Overall Rank": None}])
    rows, options = build_summary_grid(data, (0.9, 0.8))
    columns = {c["field"]: c for c in options["columnDefs"]}
    assert columns["Overall Rank"]["initialSort"] == "asc"
    assert columns["Overall Rank"]["initialSortIndex"] == 0
    assert "if (a == null) return 1" in columns["Overall Rank"]["comparator"].js_code
    assert all("initialSort" not in c for c in options["columnDefs"] if c["field"] != "Overall Rank")
    assert rows.sort_values("Overall Rank").Name.tolist() == ["First", "Second", "Unranked"]
    assert options["pinnedBottomRowData"][0]["Name"] == "Total"
