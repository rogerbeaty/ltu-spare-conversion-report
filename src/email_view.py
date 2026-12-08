"""Streamlit draft preview, intentionally without send/email integrations."""
from __future__ import annotations

import hashlib
from pathlib import Path

import streamlit as st

from src.auth import AppUser, require_admin
from src.email_draft import build_tournament_email, common_game_count, read_email_sources


def render_email_preparer(paths: list[Path], event: str, default_gender: str, actor: AppUser) -> None:
    require_admin(actor)
    try:
        uploads = [(p.name, p.read_bytes()) for p in paths]
    except OSError:
        st.error("A saved file changed or became unavailable. Close this dialog and refresh before trying again.")
        return
    sources, warnings = read_email_sources(uploads, event)
    for warning in warnings:
        st.warning(warning)
    revision = hashlib.sha256(b"common-games-v2" + event.encode())
    for name, content in sorted(uploads):
        revision.update(name.encode())
        revision.update(hashlib.sha256(content).digest())
    scope = revision.hexdigest()[:12]
    gender = st.selectbox(
        "Email for", ["Men", "Women"], index=1 if default_gender == "Women" else 0,
        key=f"email_gender_{scope}",
    )
    selected = [source for source in sources if source.gender == gender]
    unknown = [source.filename for source in sources if source.gender not in {"Men", "Women"}]
    if unknown:
        st.warning("Men/Women could not be identified for: " + ", ".join(unknown) + ". These files are not included.")
    if not selected:
        st.info(f"No matching {gender.lower()} files for {event}.")
        return
    scope += gender
    st.caption("Creates text only. Nothing is sent, and no saved data is changed.")
    st.info(
        "Totals use final game scores (Frame10Score), not Baker points. "
        "Games is the shared row count from one team file, not the sum across teams. "
        "Individual Team-game rows and Baker-game rows both count. "
        "Pin totals are calculated separately for each team."
    )
    locations = sorted({location for source in selected for location in source.locations})
    dates = sorted({date for source in selected for date in source.dates})
    date_text = dates[0] if len(dates) == 1 else f"{dates[0]} to {dates[-1]}" if dates else ""
    output_key = f"email_output_{scope}"
    with st.form(f"email_form_{scope}"):
        location = st.text_input("Bowling center / Location", value=" / ".join(locations))
        event_date = st.text_input("Event date", value=date_text)
        games_override = st.text_input(
            "Games override (optional)",
            help="Leave blank to use the shared count from the included files. If their counts differ, enter the correct event game count.",
        )
        assignments = []
        st.markdown("**Review source files and team assignments**")
        for index, source in enumerate(selected):
            token = f"{scope}_{index}"
            include = st.checkbox(source.filename, value=True, key=f"email_include_{token}")
            squads = list(dict.fromkeys(["Varsity", "JV 1", "JV 2", source.squad]))
            squad = st.selectbox("Report as", squads, index=squads.index(source.squad), key=f"email_squad_{token}")
            team_rows = sum(kind == "Team" for kind, _ in source.scores)
            baker_rows = sum(kind == "Baker" for kind, _ in source.scores)
            st.caption(f"{source.games} games (rows); {team_rows} Team scores and {baker_rows} Baker scores available.")
            if source.unnumbered_jv:
                st.caption("Unnumbered JV defaults to JV 1; confirm or change above.")
            if source.missing_scores:
                st.warning(f"{source.missing_scores} rows have missing/invalid final scores or an unrecognized game type and are excluded.")
            assignments.append((source, include, squad))
        submitted = st.form_submit_button("Build email text")
    if submitted:
        totals: dict[str, int] = {}
        included = [source for source, include, _ in assignments if include]
        games = common_game_count(included)
        for source, include, squad in assignments:
            if include:
                if source.scores:
                    totals[squad] = totals.get(squad, 0) + source.total(("Team", "Baker"))
        if games_override.strip():
            games = int(games_override.strip()) if games_override.strip().isdigit() else None
        if not location.strip() or not event_date.strip() or not totals:
            st.session_state.pop(output_key, None)
            st.warning("Enter location and date, and include at least one file with final game scores.")
        elif games is None or games <= 0:
            st.session_state.pop(output_key, None)
            counts = "; ".join(f"{source.filename}: {source.games}" for source in included)
            st.warning(
                "The included files have different game counts, or the override is invalid. "
                "Enter the correct positive whole-number Games override before building. " + counts
            )
        else:
            st.session_state[output_key] = build_tournament_email(gender, event, location, event_date, str(games), totals)
    output = st.session_state.get(output_key)
    if output:
        st.caption("Draft from your last Build. After changing inputs, rebuild before copying. Use the copy icon on each text block.")
        st.markdown("**Subject**")
        st.code(output[0], language=None)
        st.markdown("**Body**")
        st.code(output[1], language=None, wrap_lines=True)
