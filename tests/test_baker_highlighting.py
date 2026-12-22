from io import BytesIO

import pandas as pd
import pytest
from openpyxl import load_workbook

from src.report import build_summary_workbook
from src.summary_grid import build_summary_grid
from src.thresholds import baker_average_color


@pytest.mark.parametrize("value,color", [
    (18.01, "#C6EFCE"), (20, "#C6EFCE"),
    (18, "#FFEB9C"), (16.51, "#FFEB9C"), (16.5, "#FFEB9C"),
    (16.49, "#FFC7CE"), (0, "#FFC7CE"), (None, None), (float("nan"), None),
])
def test_baker_color_boundaries_and_excel(value, color):
    assert baker_average_color(value) == color
    data = pd.DataFrame([{"Name": "Alex", "Baker Avg": value}])
    ws = load_workbook(BytesIO(build_summary_workbook(data, "Men", "Event"))).active
    column = [cell.value for cell in ws[3]].index("BKR Avg") + 1
    cell = ws.cell(4, column)
    if color:
        assert cell.fill.fgColor.rgb.endswith(color[1:])
    else:
        assert cell.fill.fill_type is None


def test_grid_baker_colors_do_not_change_percentage_thresholds_or_color_ranks():
    _, options = build_summary_grid(pd.DataFrame([{
        "Name": "Alex", "Baker Avg": 18, "Baker Avg Rank": 1,
        "Single-Pin %": 0.9, "Multi-Pin %": 0.8,
    }]), (0.9, 0.8))
    columns = {column["field"]: column for column in options["columnDefs"]}
    baker_style = columns["BKR Avg"]["cellStyle"].js_code
    assert "p.value > 18.0" in baker_style
    assert "p.value >= 16.5" in baker_style
    assert "p.value == null" in baker_style
    assert "p.value >= 0.9" in columns["SP %"]["cellStyle"].js_code
    assert "p.value >= 0.8" in columns["MP %"]["cellStyle"].js_code
    assert "cellStyle" not in columns["BKR Rank"]
