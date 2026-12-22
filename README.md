# LTU Spare Conversion Report App (Option 1)

Authenticated Streamlit app that analyzes BowlSheet CSV exports and creates individual athlete PDF reports.

## What it does
- Accepts one or multiple CSVs in each upload and stores them in the configured database.
- Processes each CSV once at upload into indexed spare, strike, Baker-frame, and Team-game tables while retaining the original CSV for auditing and future rule changes.
- Requires every visitor to sign in.
- Provides `Admin` and `User` roles. Only administrators can manage users or upload, update, and delete data.
- Stores password hashes with Argon2. Plain-text passwords are never stored.
- Generates a random temporary password for each new or reset account and requires it to be changed at next sign-in.
- Lets signed-in users change their own password. An administrator can issue a temporary password when a user cannot sign in.
- Keeps users signed in across browser refreshes for up to 30 days. Signing out, changing or resetting a password, deactivating an account, or deleting an account revokes its active sessions.
- Lets you reopen or delete previously uploaded data from the app.
- Provides a two-step **Delete all data** control to remove every saved upload and reset the report.
- Combines all saved Men's files or all saved Women's files into one selected team view.
- Uses the CSV `Event` field as the tournament grouping and the filename for Men's/Women's classification.
- Classifies Varsity versus JV from BowlSheet Team Name: names containing `JV` are JV and all others are Varsity.
- Detects input format:
  - `Frame-columns` (classic BowlSheet with `Frame{n}Ball{m}...` fields)
  - `Delivery-grid` (101-column export read with fixed indices)
- Applies locked Option 1 rules:
  - Spare opportunities: first ball < 10
  - Spare made: ball1 + ball2 == 10
  - Single pin: first ball == 9
  - Multi pin: first ball < 9
  - Split misses are excluded from multi-pin attempts
  - Made splits are included
  - Full-rack leave (`1-2-3-4-5-6-7-8-9-10`) is excluded
  - Foul markers (`F`, `FOUL`) are treated as 0 knocked pins
  - After a 10th-frame strike, a Ball2/Ball3 spare conversion counts only when made; a miss is treated as an excluded fill shot for both spare statistics and Baker scoring
  - Average uses the sum of `Frame10Score` for Team games divided by the athlete's Team games
  - Mixed-athlete Team games are credited to the athlete who started the game
  - Baker games never affect Average
- Creates a downloadable ZIP containing one portrait PDF report per athlete, plus an individual PDF download when an athlete is selected.
- Provides an Excel download of the displayed Overall Summary when a specific event is selected.
- Shows each athlete's chronological Team-game scores between Baker Average and Average for selected events.
- Adds a combined Total row to every Overall Summary view.
- Supports ascending and descending sorting by clicking any Overall Summary column header.
- Sizes the Overall Summary to show all loaded rows without an internal vertical scrollbar.
- Re-uploading a corrected CSV with the same filename replaces its prior saved version; deleting a saved file removes all of its data from the report.
- Existing uploads are automatically backfilled when the processed-data schema changes. Normal filtering reads the processed tables instead of reparsing CSV content.
- Uses the limited-data fallback: when no combination has 10 attempts, combinations with 2-9 attempts move to the main table and only one-attempt combinations remain rare.
- Single Pin colors: Men use green >= 90% and yellow >= 80%; Women use green >= 85% and yellow >= 75%.
- Multi Pin colors for both teams: green >= 80% and yellow >= 50%.
- Shows a diagnostic Statistic column in filtered Ball-by-Ball Detail, including multi-stat 10th frames and excluded split misses.
- Orders Ball-by-Ball Detail by the BowlSheet game timestamp, original game row, and frame number.
- Displays event-specific Team ball detail on the left and Baker ball detail on the right; All Events athlete summaries omit frame detail.
- Displays compact Single Pin and Multi Pin combination tables side by side without tabs.

## Conservative interpretation notes
- If the source does not clearly identify foul markers, values are parsed normally.
- In delivery-grid files, format detection defaults to delivery-grid unless a `Frame1Ball1`-style header is present.
- If a bowler name for a ball is missing, parser falls back to the paired delivery bowler when applicable.

## Project structure
- `app.py` - Streamlit UI
- `src/parser.py` - CSV detection and normalization into spare-opportunity records
- `src/report.py` - preserved legacy Excel workbook builder (not exposed by the app)
- `tests/test_parser.py` - parser tests for both formats and split/full-rack behavior

## Run locally
1. Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Create `.streamlit/secrets.toml` from `.streamlit/secrets.example.toml`. For local-only use, the database URL can be:

```toml
[database]
url = "sqlite:///data/ltu_report.db"

[auth]
admin_name = "Your Name"
admin_email = "you@example.edu"
admin_password = "a-random-temporary-password"
```

The bootstrap administrator is created only when the user table is empty. The administrator must change the temporary password after first sign-in.

4. Run tests:

```bash
pytest
```

5. Start the app:

```bash
streamlit run app.py
```

6. In the browser UI:
- Sign in with an authorized account
- Administrators can upload one BowlSheet CSV or select several CSVs at once
- Administrators can add, edit, deactivate, reset, and delete users from **Admin**
- Administrators can replace a saved file by uploading a corrected CSV with the same filename
- Administrators can use **Delete saved file** or **Delete all data**
- Users can view and download reports but cannot see administration or data-management controls
- Use the download icon beside **Bowler Statistics** to download every athlete's PDF report in one ZIP file

With the local SQLite configuration, users and uploaded CSVs are stored in `data/ltu_report.db`. Parsed working copies are synchronized to `data/uploads/`. Both locations are excluded from Git. Deleting a saved file removes only the app's stored copy, not the original CSV elsewhere on the Mac.

The database retains the raw upload and its processed rows. Raw files are synchronized to the local working directory only when the upload revision changes; report summaries and filters load their normalized rows directly from the database.

## Tournament Email Drafts

Administrators can select exactly one event and click **Email** beside the report downloads.
Regular users cannot see or open this feature. The dialog rechecks the account's
current role and active status before reading source files on every interaction.
Choose **Men** or **Women**, confirm the location/date and included source files,
then click **Build email text**. The subject and body appear in text blocks with
copy icons. Nothing is sent, no email service is configured, and saved data is
not modified. The draft includes the whole event's source files for the chosen
gender, regardless of the athlete or Varsity/JV preview filters.

- Subject: `Lawrence Tech Men` or `Lawrence Tech Women`.
- Games is the shared number of matching event rows in one team's file. Five
  bowlers playing five games is 25 rows; three five-bowler Team rounds plus
  sixteen Baker games is 31 rows. If Varsity and JV each have 31 rows, Games is
  31, not 62. Counts are never added across teams. If included files have different
  counts, the draft requires a positive whole-number Games override for review.
- Team pin totals sum `Frame10Score` for both Team and Baker rows, not Baker
  performance points. Delivery-grid imports use cumulative-score column 37.
- Filenames identify Men/Women and JV numbers. Unnumbered JV is suggested as
  JV 1 with a notice; every file's Varsity/JV assignment can be corrected in the
  draft without changing saved data. Missing squads are omitted, not shown as 0.
- Dates come only from the fourth import column. Multiple dates appear as a
  range and multiple locations are listed for review. Location/date are editable.
- Missing/invalid final scores or unknown game types are visibly flagged and
  excluded from pin totals, but their event rows still count toward Games.
  Review these warnings and correct incomplete uploads before submission.
- Each gender has a separate draft. Rebuild after editing the form before
  copying. Changing saved file contents invalidates earlier prepared drafts.

## Trending Now

The all-athlete view shows textual **Heating up!** and **Cooling off** coaching
signals in one **Trending Now** expander at the bottom of the page, collapsed by
default, with up to five athletes per list. No charts or
additional database processing are required. Men/Women and Team filters apply.
Selecting events restricts the athletes to those events and uses history through
the latest selected event date, retaining earlier events for the comparison.
The individual-athlete view and exports are unchanged.

Each athlete's latest three dated tournaments are compared with all earlier
tournaments. Results are weighted by total attempts, games, or Baker frames, not
an average of event percentages. At least four tournaments are required. Each
metric needs data in at least two recent tournaments and these minimums in both
comparison periods:

| Metric | Minimum Per Period | Callout Change |
| --- | --- | --- |
| Single-pin conversion | 10 attempts | 5 percentage points |
| Multi-pin conversion | 15 attempts | 10 percentage points |
| Strike conversion | 30 attempts | 5 percentage points |
| Team average | 3 games | 10 pins |
| Baker average | 10 frames | 1 point per frame |

Changes in either direction use the same cutoffs. Lists rank the sum of changes
relative to those cutoffs. Athletes appear only in the direction with more
qualifying metrics; tied counts are omitted. The improving/declining counts
and opposing changes remain visible for context. Callouts show recent values,
denominators, earlier values, and the
three event names. Missing metrics do not count as zero performance. Events
without a usable date are excluded; same-day events are ordered by name because
their chronological order is unknown. These are descriptive coaching signals,
not statistical significance tests or predictions. Counts identify athletes
needing more history or attempts. Thresholds are defined in `src/trends.py`.

## Athlete PDF reports

The on-screen Overall Summary supports header sorting while keeping the Total row pinned at the bottom. The Name column remains pinned on the left during horizontal scrolling. Sorting happens in the browser and does not recalculate totals or alter export order.

With All Athletes selected, **Expand width** beside Overall Summary switches
the desktop report from its standard 75% width to nearly full-screen width,
reducing horizontal scrolling. **Collapse width** restores the standard layout.
The button is hidden on mobile (768px or narrower), including its layout column.
The preference lasts for the session; mobile spacing and compact individual
athlete summaries are unchanged. Exports are unaffected.

SP Rank, MP Rank, and STR Rank appear immediately after their corresponding
percentages in Overall Summary and its Excel download. Rankings use unrounded,
weighted percentages across athletes in the current Men/Women, Team, and event
scope. Highest is rank 1; ties use competition ranking (1, 1, 3). There is no
minimum-attempt cutoff, but athletes with zero attempts and the Total row have
blank ranks. Rankings appear only when All Athletes is selected. Individual
athlete views and their summary Excel downloads omit all ranking columns;
individual PDF reports remain unchanged and do not contain ranks.

Individual athlete summary tables fit their column widths instead of stretching
across the page, capped at the available screen width. The team Overall Summary
remains full width. Both layouts reserve an explicit height calculated from the
displayed rows, pinned Total, header, and horizontal scrollbar. This avoids an
intermittently collapsed embedded grid and shows every row without vertical
table scrolling or a large spacer above Total.

AVG Rank follows Average, using total Team scores divided by Team games. The
BKR Rank follows Baker Average and ranks total Baker points divided by counted
Baker frames, highest first. Zero counted frames leave BKR Rank blank.
Baker Average cells use the existing green/yellow/red palette: above 18 is
green, 16.5 through 18 inclusive is yellow, and below 16.5 is red. Blank
averages remain uncolored. This applies on screen and in summary Excel and
athlete PDF exports; the unrounded average determines the color.
The leading Overall Rank ranks the sum of SP Rank + MP Rank + STR Rank +
BKR Rank + AVG Rank; lowest sum wins. All five ranks are required, so incomplete athletes and Total
rows remain blank. Ties share a competition rank. These ranks use the same
team/event scope and are included in the summary Excel export. Overall Rank
and Name stay pinned on the left. A bold cut line follows the eighth displayed
athlete row on screen and moves with the display position when sorting; it
does not follow a particular athlete or include the pinned Total row.

Event-specific ball-by-ball detail includes a compact pin diagram on screen and in the PDF. Green pins fell on the first delivery of a rack, yellow pins on the second, and red pins remain standing after the second. The text beneath each rack shows the leave after the first delivery (without a prefix), or `Strike` when all ten pins fell on that delivery. Gray means the pin identity is unavailable or no second delivery was taken on that rack. Rack resets in the tenth frame are displayed separately. Diagrams are informational and do not change scoring, attempt counts, or fill-ball exclusions.

The download icon beside **Bowler Statistics** follows the Event filter. With **All Events** selected, it creates one ZIP containing a full report for every athlete on the selected team. With a specific event selected, it creates one ZIP containing an event-only PDF for every athlete who appears in that event. Each event PDF includes that athlete's event summary, single-pin and multi-pin combination statistics, and classified frame-by-frame detail with all three ball values. Statistic classifications use the same colored chips as the online event detail. No Google account or network connection is required.

### Team and event grouping

Include `Men` or `Women` in every uploaded filename. The app classifies filenames case-insensitively and provides Men/Women and Team filters:

- `Men` combines every saved Men's file.
- `Women` combines every saved Women's file.

The Team filter checks both the uploaded filename and BowlSheet Team Name. If either contains `JV` (case-insensitive), the file is JV; otherwise it is Varsity. A JV filename is checked again when selecting report files, so older saved classification metadata cannot include a JV file in a Varsity report. Team assignment belongs to the uploaded file, not a permanent athlete roster.

Each CSV's `Event` value is treated as the tournament name. Leave the Event filter empty for all events, select one event for event-specific statistics and downloads, or select multiple events for a combined on-screen summary. Multi-event selections are for on-screen comparison and do not create exports.

## Deploy on Streamlit Community Cloud

1. Create a persistent PostgreSQL database. Streamlit Community Cloud's local filesystem is not persistent, so SQLite is not appropriate for the deployed app.
2. Push this project to a public GitHub repository. Do not commit `.streamlit/secrets.toml`, `data/uploads/`, or `data/*.db`.
3. Sign in to [Streamlit Community Cloud](https://share.streamlit.io/) with GitHub.
4. Open the app's **Settings > Secrets** and add the `[database]` and `[auth]` values shown in `.streamlit/secrets.example.toml`.
5. Deploy or reboot the app. Streamlit installs the packages in `requirements.txt` automatically.
6. Sign in with the bootstrap administrator and immediately replace the temporary password.

### Security and persistence

- Use a persistent PostgreSQL URL in Community Cloud. The app fails closed when a cloud database URL is missing; local development falls back to SQLite.
- Keep database credentials and the bootstrap administrator password only in Streamlit Secrets; never commit them.
- A `User` can view reports, use filters, download reports, and change their own password. A user cannot see the Admin screen, uploader, saved-file selector, or delete controls.
- An `Admin` can perform all report actions, CRUD users, generate temporary passwords, and upload, replace, or delete report data.
- Password recovery does not send email. An administrator generates a new temporary password and communicates it through an approved secure channel.
- The application prevents deletion of the current account and prevents removal of the final active administrator.
