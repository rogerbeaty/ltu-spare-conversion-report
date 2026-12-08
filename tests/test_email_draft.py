from pathlib import Path
from io import BytesIO

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.auth import AppUser, AuthorizationError
from src.email_draft import build_tournament_email, common_game_count, read_email_sources


ADMIN_SETUP = (
    "from src.auth import AppUser\n"
    "actor = AppUser(1, 'Admin', 'admin@example.test', 'admin', True, False)\n"
)


def csv_data(team_rows=1, baker_rows=1, event="2026 WHAC 1", location="Jax 60"):
    rows = []
    for kind, count in (("Team", team_rows), ("Baker", baker_rows)):
        for _ in range(count):
            rows.append(dict(Event=event, EventType="Tournament", GameType=kind,
                             Date="September 26 2026 08:00:00", Location=location,
                             OilPattern="V", Team="LTU", Frame1Ball1Bowler="Alex",
                             Frame1Ball1=10, Frame10Score=200 if kind == "Team" else 180))
    return pd.DataFrame(rows).to_csv(index=False).encode()


def test_games_counts_individual_team_rows_not_team_rounds():
    sources, warnings = read_email_sources([("LTU-Men-Varsity.csv", csv_data(25, 0))], "2026 WHAC 1")
    assert not warnings
    assert sources[0].games == 25
    assert sources[0].total(("Team", "Baker")) == 5000


def test_three_team_rounds_plus_sixteen_bakers_is_thirty_one_rows():
    sources, _ = read_email_sources([("LTU-Men-Varsity.csv", csv_data(15, 16))], "2026 WHAC 1")
    assert sources[0].games == 31
    assert sources[0].total(("Team", "Baker")) == 15 * 200 + 16 * 180
    assert sources[0].locations == ("Jax 60",)
    assert sources[0].dates == ("2026-09-26",)


def test_filename_gender_and_jv_numbers_override_misleading_team_field():
    content = csv_data().decode().replace(",LTU,", ",JV 1,").encode()
    sources, _ = read_email_sources([
        ("abc123__LTU-Women-JV2.csv", content),
        ("LTU-Men-JV-1.csv", csv_data()),
        ("LTU-Men-Varsity.csv", content),
    ], "2026 WHAC 1")
    assert [(s.gender, s.squad) for s in sources] == [("Women", "JV 2"), ("Men", "JV 1"), ("Men", "Varsity")]


def test_event_filter_and_alias_exclude_other_event_rows():
    first = pd.read_csv(BytesIO(csv_data(event="WHAC 1")))
    other = pd.read_csv(BytesIO(csv_data(event="2026 WHAC 2")))
    content = pd.concat([first, other]).to_csv(index=False).encode()
    sources, _ = read_email_sources([("LTU-Men-JV.csv", content)], "2026 WHAC 1")
    assert sources[0].games == 2
    assert sources[0].unnumbered_jv


def test_delivery_grid_reads_final_cumulative_score_and_skips_header():
    import csv
    from io import StringIO
    row = [""] * 101
    row[:7] = ["2026 WHAC 1", "Tournament", "Baker", "2026-09-26", "Jax 60", "V", "LTU JV"]
    row[37] = "210"
    row[7] = "Alex"
    row[59] = "10"
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(["Label"] * 101)
    writer.writerow(row)
    sources, warnings = read_email_sources([("LTU-Men-JV-2.csv", output.getvalue().encode())], "2026 WHAC 1")
    assert not warnings
    assert sources[0].games == 1
    assert sources[0].total(("Team", "Baker")) == 210


def test_bad_scores_are_flagged_but_matching_rows_still_count_as_games():
    df = pd.read_csv(BytesIO(csv_data(3, 0)))
    df["Frame10Score"] = [200, -1, 301]
    sources, _ = read_email_sources([("LTU-Men-Varsity.csv", df.to_csv(index=False).encode())], "2026 WHAC 1")
    assert sources[0].games == 3
    assert sources[0].missing_scores == 2
    assert sources[0].total(("Team", "Baker")) == 200


def test_subject_and_body_format_order_and_gender():
    subject, body = build_tournament_email("Women", "2026 WHAC 1", "Jax 60", "2026-09-26", "31",
                                           {"JV 2": 4000, "Varsity": 5879, "JV 1": 5000})
    assert subject == "Lawrence Tech Women"
    assert body == ("Event Name - 2026 WHAC 1\nLocation - Jax 60\nEvent Date - 2026-09-26\nGames = 31\n\n"
                    "Women's Varsity - 5,879\nWomen's JV 1 - 5,000\nWomen's JV 2 - 4,000")


def test_email_preparer_builds_copyable_text_without_send_controls(tmp_path: Path):
    path = tmp_path / "LTU-Men-Varsity.csv"
    path.write_bytes(csv_data(15, 16))
    women = tmp_path / "LTU-Women-JV2.csv"
    women.write_bytes(csv_data(25, 0, location="Women's Center"))
    code = (
        ADMIN_SETUP +
        "from pathlib import Path\nfrom src.email_view import render_email_preparer\n"
        f"render_email_preparer([Path({str(path)!r}), Path({str(women)!r})], '2026 WHAC 1', 'Men', actor)\n"
    )
    app = AppTest.from_string(code).run()
    assert not app.exception
    app.button[0].click().run()
    assert not app.exception
    assert app.code[0].value == "Lawrence Tech Men"
    assert "Games = 31" in app.code[1].value
    assert "Men's Varsity - 5,880" in app.code[1].value
    assert "Women's" not in app.code[1].value
    app.selectbox[0].select("Women").run()
    app.button[0].click().run()
    assert not app.exception
    assert app.code[0].value == "Lawrence Tech Women"
    assert "Games = 25" in app.code[1].value
    assert "Women's JV 2 - 5,000" in app.code[1].value
    assert all("send" not in button.label.lower() for button in app.button)
    assert path.read_bytes() == csv_data(15, 16)


def test_bad_csv_produces_warning_and_does_not_block_other_files():
    sources, warnings = read_email_sources([
        ("LTU-Men-broken.csv", b"not,a,delivery,grid\n"),
        ("LTU-Men-Varsity.csv", csv_data()),
    ], "2026 WHAC 1")
    assert len(warnings) == 1
    assert len(sources) == 1


def test_shared_games_is_not_summed_across_teams():
    sources, _ = read_email_sources([
        ("LTU-Women-Varsity.csv", csv_data(15, 16)),
        ("LTU-Women-JV1.csv", csv_data(15, 16)),
    ], "2026 WHAC 1")
    assert common_game_count(sources) == 31
    assert common_game_count([]) is None
    different, _ = read_email_sources([("LTU-Women-JV2.csv", csv_data(15, 15))], "2026 WHAC 1")
    assert common_game_count(sources + different) is None


def test_multiple_team_files_share_games_and_mismatch_requires_confirmation(tmp_path):
    varsity = tmp_path / "LTU-Women-Varsity.csv"
    jv = tmp_path / "LTU-Women-JV1.csv"
    varsity.write_bytes(csv_data(15, 16))
    jv.write_bytes(csv_data(15, 16))
    code = (ADMIN_SETUP + "from pathlib import Path\nfrom src.email_view import render_email_preparer\n"
            f"render_email_preparer([Path({str(varsity)!r}),Path({str(jv)!r})], '2026 WHAC 1', 'Women', actor)")
    app = AppTest.from_string(code).run()
    app.button[0].click().run()
    assert not app.exception
    assert "Games = 31\n" in app.code[1].value


    assert "Women's Varsity - 5,880" in app.code[1].value
    assert "Women's JV 1 - 5,880" in app.code[1].value
    jv.write_bytes(csv_data(15, 15))
    app.run()
    app.button[0].click().run()
    assert not app.exception
    assert len(app.code) == 0
    assert any("different game counts" in w.value for w in app.warning)
    next(x for x in app.text_input if x.label == "Games override (optional)").set_value("31")
    app.button[0].click().run()
    assert not app.exception
    assert "Games = 31\n" in app.code[1].value


@pytest.mark.parametrize("role,active", [("user", True), ("admin", False)])
def test_non_admin_or_inactive_account_cannot_read_files_or_prepare_email(tmp_path, role, active):
    from src.email_view import render_email_preparer
    actor = AppUser(2, "Account", "account@example.test", role, active, False)
    with pytest.raises(AuthorizationError, match="Administrator access"):
        render_email_preparer([tmp_path / "does-not-exist.csv"], "2026 WHAC 1", "Women", actor)
