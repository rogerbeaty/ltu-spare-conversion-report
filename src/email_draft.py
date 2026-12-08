"""Read-only tournament email preparation; no mail transport or database writes."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

import pandas as pd

from src.dataset import classify_team_from_filename
from src.parser import (
    _extract_event_format_a,
    _normalize_colname,
    _read_csv_with_fallback,
    canonicalize_event_name,
    detect_format,
    preprocess_bowlsheet_export,
)


@dataclass(frozen=True)
class EmailScoreSource:
    filename: str
    gender: str
    squad: str
    locations: tuple[str, ...]
    dates: tuple[str, ...]
    scores: tuple[tuple[str, int], ...]
    games: int
    missing_scores: int = 0
    unnumbered_jv: bool = False

    def total(self, game_types: Iterable[str]) -> int:
        included = set(game_types)
        return sum(score for game_type, score in self.scores if game_type in included)


def common_game_count(sources: Iterable[EmailScoreSource]) -> int | None:
    """Games is shared across team files, never the sum of those files' counts."""
    counts = {source.games for source in sources}
    return next(iter(counts)) if len(counts) == 1 and next(iter(counts)) > 0 else None


def _squad(filename: str) -> tuple[str, bool]:
    match = re.search(r"jv[\s_-]*(\d+)", filename, flags=re.IGNORECASE)
    if match:
        return f"JV {int(match.group(1))}", False
    if "jv" in filename.casefold():
        return "JV 1", True
    return "Varsity", False


def read_email_sources(
    uploads: Iterable[tuple[str, bytes]], event: str,
) -> tuple[list[EmailScoreSource], list[str]]:
    """Sum only actual final scores for the selected event, not Baker points.

    Frame-columns use Frame10Score. Delivery-grid uses column 37, the tenth
    cumulative score. Games means the number of matching event rows, including
    individual Team-game rows and Baker-game rows, as required for submission.
    """
    sources: list[EmailScoreSource] = []
    warnings: list[str] = []
    event = canonicalize_event_name(event)
    for stored_name, content in uploads:
        filename = stored_name.partition("__")[2] or stored_name
        gender = classify_team_from_filename(filename)
        try:
            content = preprocess_bowlsheet_export(content)
            classic = detect_format(content) == "Frame-columns"
            df = _read_csv_with_fallback(
                content, **({} if classic else {"header": None}),
                dtype=str, keep_default_na=False,
            )
            if not classic and len(df.columns) < 101:
                raise ValueError("Delivery-grid requires 101 columns")
            columns = {_normalize_colname(c): c for c in df.columns} if classic else {}
            metadata = [c for c in df.columns if "frame" not in str(c).lower()]
            events = (
                df.apply(lambda row: _extract_event_format_a(row, columns, metadata), axis=1)
                if classic else df.iloc[:, 0]
            )
            selected = df[events.map(canonicalize_event_name) == event].copy()
            if selected.empty:
                continue

            def values(key: str, position: int) -> pd.Series:
                if classic:
                    column = columns.get(key)
                    return selected[column].str.strip() if column is not None else pd.Series("", index=selected.index)
                return selected.iloc[:, position].str.strip()

            final_scores = pd.to_numeric(values("frame10score", 37), errors="coerce")
            kinds = values("gametype", 2).str.casefold().map({"team": "Team", "baker": "Baker"})
            valid = final_scores.between(0, 300) & final_scores.mod(1).eq(0) & kinds.notna()
            squad, unnumbered = _squad(filename)
            # The fourth import column is the ONLY date source.
            date_values = selected.iloc[:, 3] if len(selected.columns) > 3 else pd.Series(dtype=str)
            dates = pd.to_datetime(date_values, format="mixed", errors="coerce").dropna()
            sources.append(EmailScoreSource(
                filename=filename, gender=gender, squad=squad,
                locations=tuple(sorted(set(values("location", 4)) - {""})),
                dates=tuple(sorted({d.strftime("%Y-%m-%d") for d in dates})),
                scores=tuple((str(kinds.loc[i]), int(final_scores.loc[i])) for i in selected.index[valid]),
                games=len(selected),
                missing_scores=int((~valid).sum()), unnumbered_jv=unnumbered,
            ))
        except (ValueError, pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeError) as exc:
            warnings.append(f"Could not read {filename}: {exc}")
    return sources, warnings


def build_tournament_email(
    gender: str, event: str, location: str, event_date: str, games: str,
    totals: dict[str, int],
) -> tuple[str, str]:
    if gender not in {"Men", "Women"}:
        raise ValueError("Select Men or Women")
    subject = f"Lawrence Tech {gender}"
    body = [f"Event Name - {event.strip()}", f"Location - {location.strip()}",
            f"Event Date - {event_date.strip()}", f"Games = {games.strip()}", ""]
    for squad, total in sorted(totals.items(), key=lambda item: (item[0] != "Varsity", int(item[0].split()[-1]) if re.fullmatch(r"JV \d+", item[0]) else 0, item[0])):
        body.append(f"{gender}'s {squad} - {total:,}")
    return subject, "\n".join(body)
