from __future__ import annotations


MEN_SINGLE_PIN_THRESHOLDS = (0.90, 0.80)
WOMEN_SINGLE_PIN_THRESHOLDS = (0.85, 0.75)
MULTI_PIN_THRESHOLDS = (0.80, 0.50)
BAKER_AVERAGE_THRESHOLDS = (18.0, 16.5)


def baker_average_color(value: float | None) -> str | None:
    if value is None or value != value:
        return None
    green, yellow = BAKER_AVERAGE_THRESHOLDS
    if value > green:
        return "#C6EFCE"
    if value >= yellow:
        return "#FFEB9C"
    return "#FFC7CE"


def single_pin_thresholds(team: str) -> tuple[float, float]:
    if str(team).strip().casefold() == "women":
        return WOMEN_SINGLE_PIN_THRESHOLDS
    return MEN_SINGLE_PIN_THRESHOLDS
