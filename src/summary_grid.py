"""Sortable summary with an independent, pinned totals row."""
from __future__ import annotations

import json
import re

import pandas as pd
from st_aggrid import JsCode

from src.thresholds import BAKER_AVERAGE_THRESHOLDS, MULTI_PIN_THRESHOLDS

SUMMARY_LABELS = {
    "Single-Pin Made": "SP Made", "Single-Pin Attempts": "SP Att", "Single-Pin %": "SP %",
    "Multi-Pin Made": "MP Made", "Multi-Pin Attempts": "MP Att", "Multi-Pin %": "MP %",
    "Strikes": "STR", "Strike Attempts": "STR Att", "Strike %": "STR %",
    "Baker Pts": "BKR Pts", "Baker Frames": "BKR Frm", "Baker Avg": "BKR Avg",
    "Average": "AVG",
    "Average Rank": "AVG Rank",
    "Baker Avg Rank": "BKR Rank",
    "Single-Pin Rank": "SP Rank", "Multi-Pin Rank": "MP Rank", "Strike Rank": "STR Rank",
}


def summary_page_width_css(*, expanded: bool, athlete_detail: bool) -> str:
    """Widen the desktop report only when viewing the full team summary."""
    if not expanded or athlete_detail:
        return ""
    return """
    <style>
    @media (min-width: 769px) {
      .block-container, [data-testid="stMainBlockContainer"] {
        width: 100%;
        max-width: 98vw;
        padding-left: 1rem;
        padding-right: 1rem;
      }
    }
    </style>
    """


def summary_container_width(options: dict, *, athlete_detail: bool) -> str | int:
    """Fit individual summaries to their columns; Streamlit caps at parent width."""
    if not athlete_detail:
        return "stretch"
    return 2 + sum(column["width"] for column in options["columnDefs"])


def summary_grid_height(rows: pd.DataFrame, options: dict) -> int:
    """Reserve iframe space without relying on asynchronous auto-height messages."""
    row_count = len(rows) + len(options.get("pinnedBottomRowData", []))
    # Include borders and a horizontal scrollbar, even when all columns fit.
    return options["headerHeight"] + row_count * options["rowHeight"] + 24


def summary_grid_css(*, athlete_detail: bool) -> dict:
    styles = {
        ".ag-cell": {"padding-left": "6px", "padding-right": "6px"},
        ".ag-header-cell": {"padding-left": "6px", "padding-right": "6px"},
        ".ag-header-cell-label": {"justify-content": "center"},
        ".ag-header-cell-text": {"text-align": "center"},
        ".summary-two-line-header .ag-header-cell-text": {"white-space": "pre-line"},
        '.ag-row[row-index="7"]:not(.ag-row-pinned) .ag-cell': {
            "border-bottom": "3px solid var(--ag-foreground-color, #64748b) !important",
        },
    }
    if athlete_detail:
        # AG Grid otherwise reserves a 150px body even for a single event row.
        styles[".ag-layout-auto-height .ag-center-cols-viewport, .ag-layout-auto-height .ag-center-cols-container"] = {
            "min-height": "0 !important",
        }
    return styles


def build_summary_grid(summary: pd.DataFrame, single_thresholds: tuple[float, float]) -> tuple[pd.DataFrame, dict]:
    view = summary.rename(columns=SUMMARY_LABELS)
    is_total = view["Name"].eq("Total")
    # Keep raw numeric values for correct sorting and weighted totals. Format only in the browser.
    rows = view.loc[~is_total].reset_index(drop=True)
    totals = json.loads(view.loc[is_total].to_json(orient="records"))
    definitions = []
    for column in view.columns:
        definition = {
            "field": column, "headerName": column, "width": 58, "minWidth": 54,
            "cellDataType": "number" if column != "Name" else "text",
        }
        if " " in column:
            definition.update(
                headerName=column.replace(" ", "\n", 1),
                headerClass="summary-two-line-header",
            )
        if column == "Name":
            definition.update(pinned="left", lockPinned=True, width=200, minWidth=180,
                              cellStyle={"textAlign": "left", "whiteSpace": "nowrap"})
        else:
            if column.endswith(" Rank"):
                definition.update(width=58, minWidth=54)
            if column == "Overall Rank":
                definition.update(
                    headerName="Rank", pinned="left", lockPinned=True, width=70, minWidth=65,
                    initialSort="asc", initialSortIndex=0,
                    comparator=JsCode(
                        "function(a, b) { if (a == null && b == null) return 0; "
                        "if (a == null) return 1; if (b == null) return -1; return a - b; }"
                    ),
                )
            if column.endswith("%") or column in {"AVG", "BKR Avg"}:
                definition.update(width=76, minWidth=70)
            if column.endswith("%"):
                expression = "(Number(p.value) * 100).toFixed(2) + '%'"
            elif column == "BKR Avg":
                expression = "Number(p.value).toFixed(1)"
            elif column == "AVG":
                expression = "Number(p.value).toFixed(2)"
            elif re.fullmatch(r"Game \d+", column):
                expression = "Number(p.value).toFixed(0)"
            else:
                expression = "String(p.value)"
            definition["valueFormatter"] = JsCode(
                "function(p) { return p.value == null ? '' : " + expression + "; }"
            )
            if column in {"SP %", "MP %", "BKR Avg"}:
                green, yellow = (
                    BAKER_AVERAGE_THRESHOLDS if column == "BKR Avg" else
                    single_thresholds if column == "SP %" else MULTI_PIN_THRESHOLDS
                )
                green_operator = ">" if column == "BKR Avg" else ">="
                definition["cellStyle"] = JsCode(
                    "function(p) { const style = {textAlign:'center', color:'#17202A'}; "
                    "if(p.value == null) return {textAlign:'center'}; "
                    f"style.backgroundColor = p.value {green_operator} {green} ? '#C6EFCE' : "
                    f"p.value >= {yellow} ? '#FFEB9C' : '#FFC7CE'; return style; }}"
                )
        definitions.append(definition)
    return rows, {
        "columnDefs": definitions,
        "defaultColDef": {
            "sortable": True, "resizable": True, "editable": False,
            "wrapHeaderText": True, "autoHeaderHeight": True,
            "cellStyle": {"textAlign": "center", "whiteSpace": "nowrap"},
        },
        "pinnedBottomRowData": totals,
        "getRowId": JsCode("function(p) { return String(p.data.Name); }"),
        "getRowStyle": JsCode(
            "function(p) { if (p.node.rowPinned) return {fontWeight:'bold'}; "
            "return p.node.rowIndex === 7 ? "
            "{borderBottom:'3px solid var(--ag-foreground-color, #64748b)'} : null; }"
        ),
        "onSortChanged": JsCode(
            "function(p) { window.requestAnimationFrame(function() { "
            "if (!p.api.isDestroyed()) p.api.redrawRows(); }); }"
        ),
        "domLayout": "normal",
        "rowHeight": 35,
        "headerHeight": 40,
        "animateRows": False,
        "suppressMovableColumns": True,
        "suppressCellFocus": False,
        "enableCellTextSelection": True,
    }
