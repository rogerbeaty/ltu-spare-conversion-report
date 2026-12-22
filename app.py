from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from io import BytesIO
import inspect
import os
from pathlib import Path
import re

import pandas as pd
import extra_streamlit_components as stx
import streamlit as st
from st_aggrid import AgGrid

from src.auth import (
    ADMIN,
    AppDatabase,
    AppUser,
    AuthorizationError,
    UserInputError,
    generate_password,
)
from src.athlete_pdf import athlete_names as pdf_athlete_names
from src.athlete_pdf import athlete_report_filename, build_athlete_pdf_reports_zip, build_athlete_report_pdf
from src.dataset import (
    ALL_SQUADS,
    ALL_TEAMS,
    JV,
    MEN,
    VARSITY,
    WOMEN,
    classify_team_from_filename,
    ensure_processed_datasets,
    load_processed_datasets,
    processed_upload_metadata,
)
from src.detail import (
    add_statistic_classification,
    render_statistic_chips,
    sort_ball_by_ball_detail,
    split_team_baker_detail,
)
from src.parser import (
    canonicalize_athlete_name,
    canonicalize_event_name,
    detect_format,
    preprocess_bowlsheet_export,
)
from src.storage import (
    list_uploaded_csvs,
    sync_uploaded_csvs,
    uploaded_csv_label,
)
from src.thresholds import MULTI_PIN_THRESHOLDS, single_pin_thresholds
from src.pins import build_pin_diagram, render_pin_diagram
from src.report import add_team_game_score_columns, build_summary_workbook
from src.summary_grid import build_summary_grid, summary_container_width, summary_grid_css, summary_grid_height, summary_page_width_css
from src.rankings import add_summary_rankings
from src.trends import build_trends
from src.email_view import render_email_preparer

UPLOAD_DIR = Path(__file__).resolve().parent / "data" / "uploads"
LOCAL_DATABASE_PATH = Path(__file__).resolve().parent / "data" / "ltu_report.db"
DATASET_SCHEMA_VERSION = b"whac2-event-normalization-v19"
SHOW_ATTEMPT_DETAIL = False
AUTH_COOKIE_NAME = "ltu_spare_auth"
AUTH_SESSION_DAYS = 30
REPORT_STATE_KEYS = (
    "athlete_pdf_zip_bytes",
    "status",
    "records",
    "frame_attempts",
    "baker_frames",
    "team_games",
    "summary_rows",
    "leave_rows",
    "source_files",
    "team_scope",
    "uploaded_hash",
)


def _clear_report_state() -> None:
    for key in REPORT_STATE_KEYS:
        st.session_state[key] = None


def _reset_after_upload_change() -> None:
    _clear_report_state()
    _cached_processed_datasets.clear()
    _cached_raw_datasets.clear()
    _cached_upload_revision.clear()
    st.session_state["last_uploader_hash"] = None
    st.session_state["synced_upload_revision"] = None
    st.session_state["processed_dataset_revision"] = None
    st.session_state["upload_metadata_revision"] = None
    st.session_state["event_filter_multi"] = []
    st.session_state["athlete_filter"] = "All Athletes"
    st.session_state["uploader_key"] = st.session_state.get("uploader_key", 0) + 1


@st.dialog("Prepare tournament email", width="large")
def _prepare_tournament_email(
    paths: list[Path], event: str, gender: str, database: AppDatabase, actor: AppUser,
) -> None:
    # Dialog reruns must honor account deactivation or role changes immediately.
    user = database.get_user(actor.id)
    if user is None:
        st.error("Administrator access is required.")
        return
    try:
        render_email_preparer(paths, event, gender, user)
    except AuthorizationError as exc:
        st.error(str(exc))


@st.dialog("Delete all data")
def _confirm_delete_all_data(database, current_user) -> None:
    st.warning("This permanently deletes every saved CSV and clears the report.")
    if st.button("Confirm delete all data", type="primary", use_container_width=True):
        deleted_count = database.delete_all_uploads(current_user)
        _reset_after_upload_change()
        st.session_state["deleted_upload_count"] = deleted_count
        st.rerun()


def _download_filename(team: str, event: str) -> str:
    team_token = re.sub(r"[^a-z0-9]+", "_", team.casefold()).strip("_")
    if event == "All Events":
        return f"ltu_{team_token}_athlete_pdf_reports.zip"
    event_token = re.sub(r"[^a-z0-9]+", "_", event.casefold()).strip("_")
    return f"ltu_{team_token}_{event_token}_athlete_pdf_reports.zip"


def _summary_excel_filename(team: str, event: str) -> str:
    safe_name = re.sub(r"[^A-Za-z0-9 ._-]+", "", f"LTU {team} - {event} - Overall Summary")
    return f"{safe_name}.xlsx"


def _secret_section(name: str) -> dict[str, str]:
    try:
        section = st.secrets.get(name, {})
    except FileNotFoundError:
        return {}
    return {str(key): str(value) for key, value in section.items()}


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL") or _secret_section("database").get("url")
    if not url:
        if Path("/mount/src").exists():
            raise RuntimeError(
                "A persistent database URL is required on Streamlit Community Cloud. "
                "Add [database].url in the app's Secrets settings."
            )
        LOCAL_DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{LOCAL_DATABASE_PATH}"
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://") and "+" not in url.split("://", 1)[0]:
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


@st.cache_resource
def _get_database(url: str, schema_version: str) -> AppDatabase:
    database = AppDatabase(url)
    database.initialize()
    return database


@st.cache_data(show_spinner=False, ttl=3)
def _cached_upload_revision(_database: AppDatabase, database_url: str) -> str:
    """Avoid a cloud database round trip for every rapid filter rerun."""
    return _database.upload_revision()


def _load_processed_datasets_compat(database, stored_names, **options):
    """Pass only options supported by the deployed dataset module version."""
    supported_options = inspect.signature(load_processed_datasets).parameters
    compatible_options = {
        name: value for name, value in options.items() if name in supported_options
    }
    return load_processed_datasets(database, stored_names, **compatible_options)


@st.cache_data(show_spinner=False, max_entries=6)
def _cached_processed_datasets(
    _database: AppDatabase,
    processed_revision: str,
    stored_names: tuple[str, ...],
):
    """Reuse the lightweight screen rows while uploads are unchanged."""
    return _load_processed_datasets_compat(
        _database,
        list(stored_names),
        include_raw=False,
    )


@st.cache_data(show_spinner=False, max_entries=6)
def _cached_raw_datasets(
    _database: AppDatabase,
    processed_revision: str,
    stored_names: tuple[str, ...],
    events: tuple[str, ...] = (),
    athletes: tuple[str, ...] = (),
):
    """Load raw rows only for drill-downs and exports, then reuse them."""
    return _load_processed_datasets_compat(
        _database,
        list(stored_names),
        include_raw=True,
        include_aggregates=False,
        events=events,
        athletes=athletes,
    )


def _bootstrap_database(database: AppDatabase) -> bool:
    if database.user_count() > 0:
        return True
    auth_secrets = _secret_section("auth")
    name = auth_secrets.get("admin_name", "").strip()
    email = auth_secrets.get("admin_email", "").strip()
    password = auth_secrets.get("admin_password", "")
    if not all((name, email, password)):
        return False
    database.bootstrap_admin(name, email, password)
    return True


def _cookie_is_secure() -> bool:
    try:
        return str(st.context.url).startswith("https://")
    except Exception:
        return Path("/mount/src").exists()


def _read_auth_token() -> str | None:
    token = st.session_state.get("auth_session_token")
    if token:
        return str(token)
    if st.session_state.get("ignore_auth_cookie"):
        return None
    try:
        token = st.context.cookies.get(AUTH_COOKIE_NAME)
    except Exception:
        token = None
    if not token:
        token = cookie_manager.get(AUTH_COOKIE_NAME)
    return str(token) if token else None


def _set_auth_cookie(token: str, expires_at: datetime) -> None:
    cookie_manager.set(
        AUTH_COOKIE_NAME,
        token,
        key=f"set_auth_cookie_{st.session_state.get('auth_cookie_revision', 0)}",
        path="/",
        expires_at=expires_at,
        max_age=AUTH_SESSION_DAYS * 24 * 60 * 60,
        secure=_cookie_is_secure(),
        same_site="strict",
    )


def _start_auth_session(database: AppDatabase, user: AppUser) -> None:
    token, expires_at = database.create_auth_session(
        user,
        lifetime=timedelta(days=AUTH_SESSION_DAYS),
    )
    st.session_state["authenticated_user_id"] = user.id
    st.session_state["auth_session_token"] = token
    st.session_state.pop("ignore_auth_cookie", None)
    st.session_state["auth_cookie_revision"] = st.session_state.get("auth_cookie_revision", 0) + 1
    _set_auth_cookie(token, expires_at)


def _logout(database: AppDatabase) -> None:
    token = _read_auth_token()
    database.revoke_auth_session(token)
    st.session_state.pop("authenticated_user_id", None)
    st.session_state.pop("auth_session_token", None)
    st.session_state.pop("application_section", None)
    st.session_state["ignore_auth_cookie"] = True
    st.session_state["auth_cookie_revision"] = st.session_state.get("auth_cookie_revision", 0) + 1
    cookie_manager.set(
        AUTH_COOKIE_NAME,
        "",
        key=f"clear_auth_cookie_{st.session_state['auth_cookie_revision']}",
        path="/",
        expires_at=datetime.now(timezone.utc) - timedelta(days=1),
        max_age=0,
        secure=_cookie_is_secure(),
        same_site="strict",
    )
    _clear_report_state()


def _render_login(database: AppDatabase) -> AppUser:
    token = _read_auth_token()
    if token:
        user = database.authenticate_session(token)
        if user is not None:
            st.session_state["authenticated_user_id"] = user.id
            st.session_state["auth_session_token"] = token
            return user
        _logout(database)

    user_id = st.session_state.get("authenticated_user_id")
    if user_id is not None:
        user = database.get_user(int(user_id))
        if user is not None and user.active:
            _start_auth_session(database, user)
            return user
        _logout(database)

    st.title("LTU Spare Conversion Report")
    st.subheader("Sign in")
    with st.form("login_form", clear_on_submit=False):
        email = st.text_input("Email", autocomplete="email")
        password = st.text_input("Password", type="password", autocomplete="current-password")
        submitted = st.form_submit_button("Sign in", type="primary")
    if submitted:
        try:
            user = database.authenticate(email, password)
        except UserInputError:
            user = None
        if user is None:
            st.error("The email or password is incorrect.")
        else:
            _start_auth_session(database, user)
            return user
    st.stop()


def _render_required_password_change(database: AppDatabase, user: AppUser) -> None:
    if not user.must_change_password:
        return
    st.title("Set a new password")
    st.info("Your temporary password must be changed before you can access reports.")
    with st.form("required_password_change"):
        current_password = st.text_input("Temporary password", type="password")
        new_password = st.text_input("New password", type="password")
        confirm_password = st.text_input("Confirm new password", type="password")
        submitted = st.form_submit_button("Update password", type="primary")
    if submitted:
        if new_password != confirm_password:
            st.error("The new passwords do not match.")
        else:
            try:
                updated_user = database.change_password(user, current_password, new_password)
            except UserInputError as exc:
                st.error(str(exc))
            else:
                _start_auth_session(database, updated_user)
                st.success("Password updated.")
                return
    if st.button("Sign out"):
        _logout(database)
        st.stop()
    st.stop()


def _selected_section(user: AppUser) -> str:
    if not user.is_admin:
        st.session_state["application_section"] = "Report"
        return "Report"
    selected = st.session_state.get("application_section", "Report")
    if selected not in {"Report", "Admin"}:
        selected = "Report"
        st.session_state["application_section"] = selected
    return selected


def _render_profile_menu(database: AppDatabase, user: AppUser, selected_section: str) -> None:
    with st.popover(
        user.name,
        icon=":material/account_circle:",
        use_container_width=True,
    ):
        st.caption(user.email)
        st.caption(f"Role: {user.role.title()}")
        with st.form("self_password_change"):
            current_password = st.text_input("Current password", type="password")
            new_password = st.text_input("New password", type="password")
            confirm_password = st.text_input("Confirm password", type="password")
            change_submitted = st.form_submit_button("Change password")
        if change_submitted:
            if new_password != confirm_password:
                st.error("The new passwords do not match.")
            else:
                try:
                    updated_user = database.change_password(user, current_password, new_password)
                except UserInputError as exc:
                    st.error(str(exc))
                else:
                    _start_auth_session(database, updated_user)
                    st.success("Password updated.")
        if user.is_admin:
            destination = "Report" if selected_section == "Admin" else "Admin"
            if st.button(f"{destination} View", use_container_width=True):
                st.session_state["application_section"] = destination
                st.rerun()
        if st.button("Sign out", use_container_width=True):
            _logout(database)
            st.stop()


def _render_admin_screen(database: AppDatabase, actor: AppUser) -> None:
    st.subheader("Administration")
    st.caption("Manage authorized users and their report access.")

    users = database.list_users(actor)
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Name": user.name,
                    "Email": user.email,
                    "Role": user.role.title(),
                    "Active": user.active,
                    "Password change required": user.must_change_password,
                }
                for user in users
            ]
        ),
        hide_index=True,
        width="stretch",
    )

    create_tab, edit_tab = st.tabs(["Add user", "Edit user"])
    with create_tab:
        with st.form("create_user_form", clear_on_submit=True):
            name = st.text_input("Name")
            email = st.text_input("Email")
            role_label = st.selectbox("Role", ["User", "Admin"])
            submitted = st.form_submit_button("Create user", type="primary")
        if submitted:
            temporary_password = generate_password()
            try:
                created = database.create_user(
                    actor,
                    name,
                    email,
                    role_label.casefold(),
                    password=temporary_password,
                )
            except (AuthorizationError, UserInputError) as exc:
                st.error(str(exc))
            else:
                st.success(f"Created {created.name}. Share this temporary password securely; it is shown once.")
                st.code(temporary_password, language=None)

    with edit_tab:
        user_by_label = {f"{user.name} ({user.email})": user for user in users}
        selected_label = st.selectbox("User", list(user_by_label), key="admin_selected_user")
        selected = user_by_label[selected_label]
        with st.form("edit_user_form"):
            edit_name = st.text_input("Name", value=selected.name)
            edit_email = st.text_input("Email", value=selected.email)
            edit_role = st.selectbox(
                "Role",
                ["User", "Admin"],
                index=1 if selected.role == ADMIN else 0,
            )
            edit_active = st.checkbox("Active", value=selected.active)
            update_submitted = st.form_submit_button("Save changes", type="primary")
        if update_submitted:
            try:
                database.update_user(
                    actor,
                    selected.id,
                    name=edit_name,
                    email=edit_email,
                    role=edit_role.casefold(),
                    active=edit_active,
                )
            except (AuthorizationError, UserInputError) as exc:
                st.error(str(exc))
            else:
                st.success("User updated.")
                st.rerun()

        reset_col, delete_col = st.columns(2)
        with reset_col:
            if st.button("Generate temporary password", use_container_width=True):
                try:
                    temporary_password = database.reset_password(actor, selected.id)
                except (AuthorizationError, UserInputError) as exc:
                    st.error(str(exc))
                else:
                    st.success("The password was reset and must be changed at next sign-in.")
                    st.code(temporary_password, language=None)
        with delete_col:
            with st.popover("Delete user", use_container_width=True):
                st.warning(f"Permanently delete {selected.name}?")
                if st.button("Confirm delete user", type="primary", use_container_width=True):
                    try:
                        database.delete_user(actor, selected.id)
                    except (AuthorizationError, UserInputError) as exc:
                        st.error(str(exc))
                    else:
                        st.rerun()

def _toggle_summary_width() -> None:
    st.session_state["summary_expanded"] = not st.session_state.get("summary_expanded", False)


st.set_page_config(page_title="LTU Spare Conversion Report", layout="wide")
cookie_manager = stx.CookieManager(key="ltu_auth_cookie_manager")
st.markdown(
    """
    <style>
    .block-container,
    [data-testid="stMainBlockContainer"] {
      max-width: 75vw;
      margin-left: auto;
      margin-right: auto;
      padding-top: 2rem !important;
    }
    @media (max-width: 768px) {
      .st-key-toggle_summary_width,
      [data-testid="stColumn"]:has(.st-key-toggle_summary_width) {
        display: none !important;
      }
      .block-container,
      [data-testid="stMainBlockContainer"] {
        width: 100%;
        max-width: 100vw;
        padding-top: 1rem !important;
        padding-left: 0.35rem !important;
        padding-right: 0.35rem !important;
      }
    }
    [data-testid="stElementContainer"]:has(
      iframe[title="extra_streamlit_components.CookieManager.cookie_manager"]
    ) {
      display: none !important;
      height: 0 !important;
      margin: 0 !important;
    }
    #MainMenu {
      visibility: hidden;
    }
    [data-testid="stAppDeployButton"] {
      display: none !important;
    }
    div[data-testid="stDownloadButton"] {
      display: flex;
      justify-content: flex-end;
      width: 100%;
    }
    div[data-testid="stDownloadButton"] button {
      width: 2.75rem;
      min-width: 2.75rem;
      margin-left: auto;
      padding-left: 0.65rem;
      padding-right: 0.65rem;
    }
    div[data-testid="stDownloadButton"] button p {
      font-size: 0;
    }
    [data-testid="stMultiSelect"] [data-baseweb="tag"],
    span[data-baseweb="tag"] {
      background-color: #1f5a94 !important;
      color: #ffffff !important;
    }
    [data-testid="stMultiSelect"] [data-baseweb="tag"]:hover,
    span[data-baseweb="tag"]:hover {
      background-color: #174573 !important;
    }
    [data-testid="stMultiSelect"] [data-baseweb="tag"] span,
    [data-testid="stMultiSelect"] [data-baseweb="tag"] svg,
    span[data-baseweb="tag"] span,
    span[data-baseweb="tag"] svg {
      color: #ffffff !important;
      fill: #ffffff !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)
width_css = summary_page_width_css(
    expanded=st.session_state.get("summary_expanded", False),
    athlete_detail=st.session_state.get("athlete_filter", "All Athletes") != "All Athletes",
)
if width_css:
    st.markdown(width_css, unsafe_allow_html=True)
try:
    database_url = _database_url()
    database = _get_database(database_url, DATASET_SCHEMA_VERSION.decode("ascii"))
except RuntimeError as exc:
    st.title("LTU Spare Conversion Report")
    st.error(str(exc))
    st.stop()
database_ready = st.session_state.get("database_ready_url") == database_url
if not database_ready and not _bootstrap_database(database):
    st.title("LTU Spare Conversion Report")
    st.error("Authentication is not configured. Add the database and initial administrator settings.")
    st.code(
        '[database]\nurl = "postgresql://..."\n\n'
        '[auth]\nadmin_name = "Report Administrator"\n'
        'admin_email = "admin@example.edu"\nadmin_password = "a-strong-temporary-password"',
        language="toml",
    )
    st.stop()
st.session_state["database_ready_url"] = database_url

current_user = _render_login(database)
_render_required_password_change(database, current_user)
if current_user.is_admin:
    st.markdown(
        '<style>[data-testid="stAppDeployButton"] { display: flex !important; }</style>',
        unsafe_allow_html=True,
    )

selected_page = _selected_section(current_user)

title_col, profile_col = st.columns([8, 2])
with title_col:
    st.title("LTU Spare Conversion Report")
with profile_col:
    st.write("")
    _render_profile_menu(database, current_user, selected_page)

if selected_page == "Admin":
    _render_admin_screen(database, current_user)
    st.stop()

upload_revision = _cached_upload_revision(database, database_url)
parser_version = DATASET_SCHEMA_VERSION.decode("ascii")
processed_dataset_revision = f"{parser_version}:{upload_revision}"
if st.session_state.get("processed_dataset_revision") != processed_dataset_revision:
    ensure_processed_datasets(database, parser_version)
    _cached_processed_datasets.clear()
    _cached_raw_datasets.clear()
    st.session_state["processed_dataset_revision"] = processed_dataset_revision
if (
    st.session_state.get("synced_upload_revision") != upload_revision
    or not UPLOAD_DIR.exists()
):
    sync_uploaded_csvs(
        UPLOAD_DIR,
        [(upload.stored_name, upload.content) for upload in database.list_uploads()],
    )
    st.session_state["synced_upload_revision"] = upload_revision

if "athlete_pdf_zip_bytes" not in st.session_state:
    st.session_state["athlete_pdf_zip_bytes"] = None
if "status" not in st.session_state:
    st.session_state["status"] = None
if "records" not in st.session_state:
    st.session_state["records"] = None
if "frame_attempts" not in st.session_state:
    st.session_state["frame_attempts"] = None
if "baker_frames" not in st.session_state:
    st.session_state["baker_frames"] = None
if "team_games" not in st.session_state:
    st.session_state["team_games"] = None
if "summary_rows" not in st.session_state:
    st.session_state["summary_rows"] = None
if "leave_rows" not in st.session_state:
    st.session_state["leave_rows"] = None
if "source_files" not in st.session_state:
    st.session_state["source_files"] = []
if "team_scope" not in st.session_state:
    st.session_state["team_scope"] = ALL_TEAMS
if "uploaded_hash" not in st.session_state:
    st.session_state["uploaded_hash"] = None
if "last_uploader_hash" not in st.session_state:
    st.session_state["last_uploader_hash"] = None
if "uploader_key" not in st.session_state:
    st.session_state["uploader_key"] = 0

if current_user.is_admin:
    uploaded_files = st.file_uploader(
        "Upload BowlSheet CSVs",
        type=["csv"],
        accept_multiple_files=True,
        key=f"csv_uploader_{st.session_state['uploader_key']}",
    )

    if uploaded_files:
        upload_entries = [
            (uploaded.name, uploaded.getvalue())
            for uploaded in uploaded_files
        ]
        batch_hash = hashlib.sha256()
        for original_name, uploaded_bytes in upload_entries:
            batch_hash.update(original_name.encode("utf-8"))
            batch_hash.update(b"\0")
            batch_hash.update(uploaded_bytes)
            batch_hash.update(b"\0")
        uploader_hash = batch_hash.hexdigest()
        if st.session_state.get("last_uploader_hash") != uploader_hash:
            stored_uploads = database.save_uploads(current_user, upload_entries)
            _cached_upload_revision.clear()
            ensure_processed_datasets(database, parser_version)
            upload_revision = _cached_upload_revision(database, database_url)
            st.session_state["processed_dataset_revision"] = (
                f"{parser_version}:{upload_revision}"
            )
            sync_uploaded_csvs(
                UPLOAD_DIR,
                [(upload.stored_name, upload.content) for upload in database.list_uploads()],
            )
            st.session_state["synced_upload_revision"] = upload_revision
            st.session_state["selected_saved_file"] = stored_uploads[-1].stored_name
            st.session_state["last_uploader_hash"] = None
            st.session_state["uploader_key"] += 1
            st.rerun()

saved_files = list_uploaded_csvs(UPLOAD_DIR)
saved_names = [path.name for path in saved_files]
saved_options = [""] + saved_names
if "selected_saved_file" not in st.session_state:
    st.session_state["selected_saved_file"] = saved_names[0] if saved_names else ""
elif st.session_state["selected_saved_file"] not in saved_options:
    st.session_state["selected_saved_file"] = saved_names[0] if saved_names else ""

available_teams = {classify_team_from_filename(path.name) for path in saved_files}
team_options = [team for team in (MEN, WOMEN) if team in available_teams]
if not team_options:
    team_options = [MEN, WOMEN]
if st.session_state.get("team_data_scope") not in team_options:
    st.session_state["team_data_scope"] = team_options[0]
team_scope = st.session_state["team_data_scope"]

if st.session_state.get("upload_metadata_revision") != processed_dataset_revision:
    st.session_state["upload_metadata"] = processed_upload_metadata(database)
    st.session_state["upload_metadata_revision"] = processed_dataset_revision
upload_metadata = st.session_state.get("upload_metadata", {})
file_squads = {
    # Check the filename at selection time too: persisted metadata can predate
    # the filename rule, including during a running server's code reload.
    path: JV
    if "jv" in (path.name.partition("__")[2] or path.name).casefold()
    else upload_metadata.get(path.name, (classify_team_from_filename(path.name), VARSITY))[1]
    for path in saved_files
}
team_paths = [
    path
    for path in saved_files
    if team_scope == ALL_TEAMS or classify_team_from_filename(path.name) == team_scope
]
available_squads = {file_squads[path] for path in team_paths}
squad_options = [ALL_SQUADS] + [
    squad
    for squad in (VARSITY, JV)
    if squad in available_squads
]
if st.session_state.get("squad_data_scope") not in squad_options:
    st.session_state["squad_data_scope"] = ALL_SQUADS
squad_scope = st.session_state["squad_data_scope"]

if current_user.is_admin:
    with st.expander("Manage uploaded data", expanded=False):
        saved_col, delete_col, delete_all_col = st.columns([4, 1, 1])
        with saved_col:
            selected_saved_file = st.selectbox(
                "Saved file",
                options=saved_options,
                key="selected_saved_file",
                format_func=lambda value: "No saved file selected"
                if not value
                else uploaded_csv_label(UPLOAD_DIR / value),
            )
        with delete_col:
            st.write("")
            st.write("")
            if st.button("Delete saved file", disabled=not selected_saved_file):
                database.delete_upload(current_user, selected_saved_file)
                _reset_after_upload_change()
                st.rerun()
        with delete_all_col:
            st.write("")
            st.write("")
            if st.button(
                "Delete all data",
                disabled=not saved_files,
                use_container_width=True,
            ):
                _confirm_delete_all_data(database, current_user)

deleted_upload_count = st.session_state.pop("deleted_upload_count", None)
if deleted_upload_count is not None:
    st.success(f"Deleted {deleted_upload_count} saved file(s). The report is now empty.")

selected_paths = [
    path
    for path in team_paths
    if squad_scope == ALL_SQUADS or file_squads[path] == squad_scope
]
if selected_paths:
    dataset_hash = hashlib.sha256()
    dataset_hash.update(DATASET_SCHEMA_VERSION)
    dataset_hash.update(team_scope.encode("utf-8"))
    dataset_hash.update(squad_scope.encode("utf-8"))
    dataset_hash.update(upload_revision.encode("utf-8"))
    for path in sorted(selected_paths, key=lambda item: item.name):
        dataset_hash.update(path.name.encode("utf-8"))
    combined_hash = dataset_hash.hexdigest()

    if st.session_state.get("uploaded_hash") != combined_hash:
        combined = _cached_processed_datasets(
            database,
            processed_dataset_revision,
            tuple(path.name for path in selected_paths),
        )
        event_values: set[str] = set()
        athlete_values: set[str] = set()
        for frame in (
            combined.summary_rows,
            combined.leave_rows,
        ):
            if not frame.empty and "event" in frame.columns:
                event_values.update(frame["event"].dropna().astype(str))
            if not frame.empty and "athlete" in frame.columns:
                athlete_values.update(frame["athlete"].dropna().astype(str))
        st.session_state["athlete_pdf_zip_bytes"] = None
        st.session_state["status"] = {
            "events_found": len(event_values),
            "athletes_found": len(athlete_values),
            "files_loaded": len(combined.source_files),
        }
        st.session_state["records"] = None
        st.session_state["frame_attempts"] = None
        st.session_state["baker_frames"] = None
        st.session_state["team_games"] = combined.team_games.copy()
        st.session_state["summary_rows"] = combined.summary_rows.copy()
        st.session_state["leave_rows"] = combined.leave_rows.copy()
        st.session_state["source_files"] = combined.source_files
        st.session_state["team_scope"] = team_scope
        st.session_state["uploaded_hash"] = combined_hash
else:
    _clear_report_state()

SUMMARY_COLUMNS = [
    "Name",
    "Single-Pin Made",
    "Single-Pin Attempts",
    "Single-Pin %",
    "Multi-Pin Made",
    "Multi-Pin Attempts",
    "Multi-Pin %",
    "Strikes",
    "Strike Attempts",
    "Strike %",
    "Baker Pts",
    "Baker Frames",
    "Baker Avg",
    "Average",
]


def _build_summary_preview_from_aggregates(
    summary_rows: pd.DataFrame | None,
    athlete_filter: str | None = None,
    group_by_event_for_athlete: bool = False,
    include_total_row: bool = True,
) -> pd.DataFrame:
    if summary_rows is None or summary_rows.empty:
        return pd.DataFrame(columns=SUMMARY_COLUMNS)

    data = summary_rows.copy()
    if athlete_filter is not None:
        data = data[data["athlete"] == athlete_filter].copy()
    if data.empty:
        return pd.DataFrame(columns=SUMMARY_COLUMNS)

    sum_columns = [
        "single_made",
        "single_attempts",
        "multi_made",
        "multi_attempts",
        "strikes",
        "strike_attempts",
        "baker_points",
        "baker_frames",
        "team_score_total",
        "team_games",
    ]
    for column in sum_columns:
        data[column] = pd.to_numeric(data[column], errors="coerce").fillna(0)
    data["__sort_date"] = pd.to_datetime(
        data["event_date"], errors="coerce", format="mixed"
    )

    group_column = "event" if athlete_filter is not None and group_by_event_for_athlete else "athlete"
    grouped = (
        data.groupby(group_column, dropna=False)
        .agg(**{column: (column, "sum") for column in sum_columns}, __sort_date=("__sort_date", "min"))
        .reset_index()
        .rename(columns={group_column: "Name"})
    )
    grouped["Name"] = grouped["Name"].astype(str)
    if group_column == "event":
        grouped = grouped.sort_values(["__sort_date", "Name"], na_position="last")
    else:
        grouped = grouped.sort_values("Name")

    out = _format_aggregate_summary(grouped)
    if include_total_row:
        totals = {column: data[column].sum() for column in sum_columns}
        totals["Name"] = "Total"
        out = pd.concat([out, _format_aggregate_summary(pd.DataFrame([totals]))], ignore_index=True)
    return out.reset_index(drop=True)


def _format_aggregate_summary(grouped: pd.DataFrame) -> pd.DataFrame:
    def ratio(numerator: str, denominator: str) -> pd.Series:
        denominator_values = grouped[denominator].where(grouped[denominator] != 0)
        return grouped[numerator] / denominator_values

    return pd.DataFrame(
        {
            "Name": grouped["Name"],
            "Single-Pin Made": grouped["single_made"].astype(int),
            "Single-Pin Attempts": grouped["single_attempts"].astype(int),
            "Single-Pin %": ratio("single_made", "single_attempts"),
            "Multi-Pin Made": grouped["multi_made"].astype(int),
            "Multi-Pin Attempts": grouped["multi_attempts"].astype(int),
            "Multi-Pin %": ratio("multi_made", "multi_attempts"),
            "Strikes": grouped["strikes"].astype(int),
            "Strike Attempts": grouped["strike_attempts"].astype(int),
            "Strike %": ratio("strikes", "strike_attempts"),
            "Baker Pts": grouped["baker_points"].astype(int),
            "Baker Frames": grouped["baker_frames"].astype(int),
            "Baker Avg": ratio("baker_points", "baker_frames"),
            "Average": ratio("team_score_total", "team_games"),
        },
        columns=SUMMARY_COLUMNS,
    )


def _build_strike_attempt_detail(frame_attempts: pd.DataFrame | None, athlete: str) -> pd.DataFrame:
    cols = ["Event", "Date", "Game Type", "Frame", "Ball", "Pins", "Result"]
    if frame_attempts is None or frame_attempts.empty:
        return pd.DataFrame(columns=cols)

    detail = frame_attempts[frame_attempts["athlete"] == athlete].copy()
    if detail.empty:
        return pd.DataFrame(columns=cols)

    detail["Event"] = detail["event"].fillna("").astype(str)
    detail["Date"] = detail["game_date"].fillna("").astype(str)
    detail["Game Type"] = detail["game_type"].fillna("").astype(str)
    detail["Frame"] = detail["frame"]
    detail["Ball"] = detail["ball"]
    detail["Pins"] = pd.to_numeric(detail["pins"], errors="coerce").apply(
        lambda value: "" if pd.isna(value) else int(value)
    )
    detail["Result"] = detail["is_strike"].map({True: "Strike", False: "Miss"})
    detail["__date"] = pd.to_datetime(detail["game_date"], errors="coerce")
    ball_order = {"Ball1": 1, "Ball2": 2, "Ball3": 3}
    detail["__ball"] = detail["ball"].map(ball_order).fillna(0)
    detail = detail.sort_values(["__date", "game_id", "frame", "__ball"], na_position="last")
    return detail[cols].reset_index(drop=True)


def _uses_limited_data_rule(common: pd.DataFrame, rare: pd.DataFrame) -> bool:
    return (not common.empty and (common["Attempts"] < 10).all()) or (
        common.empty and not rare.empty and (rare["Attempts"] == 1).all()
    )


def _common_combinations_caption(common: pd.DataFrame, rare: pd.DataFrame) -> str:
    if _uses_limited_data_rule(common, rare):
        return "Common (limited data)"
    return "Common (Attempts >= 10)"


def _rare_combinations_label(label: str, common: pd.DataFrame, rare: pd.DataFrame) -> str:
    threshold = "1 attempt" if _uses_limited_data_rule(common, rare) else "Attempts < 10"
    return f"Rare {label} ({threshold})"


def _group_leave_aggregates(
    leave_rows: pd.DataFrame | None,
    athlete: str | None,
    is_single: bool,
) -> pd.DataFrame:
    if leave_rows is None or leave_rows.empty:
        return pd.DataFrame(columns=["Pin Leave", "Made", "Attempts", "Make %"])
    section = leave_rows[leave_rows["is_single"] == is_single]
    if athlete is not None:
        section = section[section["athlete"] == athlete]
    if section.empty:
        return pd.DataFrame(columns=["Pin Leave", "Made", "Attempts", "Make %"])
    grouped = (
        section.groupby("pin_leave", dropna=False)
        .agg(Made=("made", "sum"), Attempts=("attempts", "sum"))
        .reset_index()
        .rename(columns={"pin_leave": "Pin Leave"})
    )
    grouped = grouped[grouped["Attempts"] > 0].copy()
    grouped["Make %"] = grouped["Made"] / grouped["Attempts"]
    return grouped


def _build_leave_preview_from_aggregates(
    leave_rows: pd.DataFrame | None,
    athlete: str | None,
    is_single: bool,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    grouped = _group_leave_aggregates(leave_rows, athlete, is_single)
    if grouped.empty:
        return grouped, grouped
    common = grouped[grouped["Attempts"] >= 10].copy()
    common = common.sort_values(["Make %", "Attempts", "Pin Leave"], ascending=[True, False, True])
    rare = grouped[grouped["Attempts"] < 10].copy()
    rare = rare.sort_values(["Make %", "Attempts", "Pin Leave"], ascending=[True, False, True])
    if common.empty and not rare.empty:
        return rare[rare["Attempts"] > 1].copy(), rare[rare["Attempts"] == 1].copy()
    return common, rare


def _build_leave_preview_all_from_aggregates(
    leave_rows: pd.DataFrame | None,
    athlete: str | None,
    is_single: bool,
) -> pd.DataFrame:
    grouped = _group_leave_aggregates(leave_rows, athlete, is_single)
    return grouped.sort_values(
        ["Make %", "Attempts", "Pin Leave"],
        ascending=[True, False, True],
    )


def _read_csv_with_fallback_local(csv_bytes: bytes, header: int | None = 0) -> pd.DataFrame:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin1"):
        try:
            return pd.read_csv(BytesIO(csv_bytes), encoding=enc, header=header)
        except UnicodeDecodeError:
            continue
    return pd.read_csv(BytesIO(csv_bytes), encoding="utf-8", encoding_errors="replace", header=header)


def _build_ball_by_ball_detail(
    csv_bytes: bytes | None,
    selected_event: str,
    selected_athlete: str,
    include_event: bool = False,
    include_athlete: bool = False,
    team_vs_baker_view: bool = False,
    include_bowler_metadata: bool = False,
) -> pd.DataFrame:
    base_cols = [
        "Game ID",
        "Frame",
        "Points",
        "Ball1",
        "Ball2",
        "Ball3",
        "Pin Diagram",
        "Game Type",
        "__Game Date",
        "__Game Order",
    ]
    if include_bowler_metadata:
        base_cols += ["__Ball1 Bowler", "__Ball2 Bowler", "__Ball3 Bowler", "__Ball3 Leave"]
    prefix_cols = (["Event"] if include_event else []) + (["Athlete"] if include_athlete else [])
    cols = prefix_cols + base_cols
    if not csv_bytes:
        return pd.DataFrame(columns=cols)

    csv_bytes = preprocess_bowlsheet_export(csv_bytes)
    fmt = detect_format(csv_bytes)
    rows: list[dict[str, object]] = []
    selected_event = str(canonicalize_event_name(selected_event))
    selected_athlete = str(canonicalize_athlete_name(selected_athlete))
    filter_event = selected_event != "All Events"
    filter_athlete = bool(selected_athlete) and selected_athlete != "All Athletes"

    if fmt == "Frame-columns":
        df = _read_csv_with_fallback_local(csv_bytes, header=0)
        for game_id, (_, row) in enumerate(df.iterrows()):
            event = str(canonicalize_event_name(row.get("Event", "")))
            if filter_event and event != selected_event:
                continue
            game_type = str(row.get("GameType", "")).strip()
            game_date = str(row.get("Date", "")).strip()
            for frame in range(1, 11):
                b1_bowler = str(canonicalize_athlete_name(row.get(f"Frame{frame}Ball1Bowler", "")))
                b2_bowler = str(canonicalize_athlete_name(row.get(f"Frame{frame}Ball2Bowler", "")))
                b3_bowler = (
                    str(canonicalize_athlete_name(row.get("Frame10Ball3Bowler", "")))
                    if frame == 10
                    else ""
                )
                athlete = b1_bowler or b2_bowler or b3_bowler
                if filter_athlete and selected_athlete not in {b1_bowler, b2_bowler, b3_bowler}:
                    continue
                out_row = {
                    "Game ID": int(game_id),
                    "Frame": frame,
                    "Points": "",
                    "Ball1": row.get(f"Frame{frame}Ball1"),
                    "Ball2": row.get(f"Frame{frame}Ball2"),
                    "Ball3": row.get("Frame10Ball3") if frame == 10 else "",
                    "Pin Diagram": build_pin_diagram(
                        row.get(f"Frame{frame}Ball1"), row.get(f"Frame{frame}Ball2"),
                        row.get("Frame10Ball3") if frame == 10 else None,
                        row.get(f"Frame{frame}Ball1Pins"), row.get(f"Frame{frame}Ball2Pins"),
                        row.get("Frame10Ball3Pins") if frame == 10 else None,
                    ),
                    "__Ball3 Leave": row.get("Frame10Ball3Pins") if frame == 10 else None,
                    "Game Type": game_type,
                    "__Game Date": game_date,
                    "__Game Order": int(game_id),
                }
                if include_bowler_metadata:
                    out_row.update(
                        {
                            "__Ball1 Bowler": b1_bowler,
                            "__Ball2 Bowler": b2_bowler,
                            "__Ball3 Bowler": b3_bowler,
                        }
                    )
                if include_athlete:
                    out_row["Athlete"] = athlete
                if include_event:
                    out_row["Event"] = event
                rows.append(out_row)
    else:
        df = _read_csv_with_fallback_local(csv_bytes, header=None)
        for game_id, (_, row) in enumerate(df.iterrows()):
            event = str(canonicalize_event_name(row.get(0, "")))
            if filter_event and event != selected_event:
                continue
            game_type = str(row.get(2, "")).strip()
            game_date = str(row.get(3, "")).strip()
            bowlers = [str(canonicalize_athlete_name(row.get(i, ""))) for i in range(7, 28)]
            knocked = [row.get(i) for i in range(59, 80)]
            for frame in range(1, 10):
                i = (frame - 1) * 2
                b1_bowler, b2_bowler = bowlers[i], bowlers[i + 1]
                athlete = b1_bowler or b2_bowler
                if filter_athlete and selected_athlete not in {b1_bowler, b2_bowler}:
                    continue
                out_row = {
                    "Game ID": int(game_id),
                    "Frame": frame,
                    "Points": "",
                    "Ball1": knocked[i],
                    "Ball2": knocked[i + 1],
                    "Ball3": "",
                    "Pin Diagram": build_pin_diagram(
                        knocked[i], knocked[i + 1], leave1=row.get(80 + i), leave2=row.get(81 + i),
                    ),
                    "Game Type": game_type,
                    "__Game Date": game_date,
                    "__Game Order": int(game_id),
                }
                if include_bowler_metadata:
                    out_row.update(
                        {
                            "__Ball1 Bowler": b1_bowler,
                            "__Ball2 Bowler": b2_bowler,
                            "__Ball3 Bowler": "",
                        }
                    )
                if include_athlete:
                    out_row["Athlete"] = athlete
                if include_event:
                    out_row["Event"] = event
                rows.append(out_row)
            b1_bowler, b2_bowler, b3_bowler = bowlers[18], bowlers[19], bowlers[20]
            athlete = b1_bowler or b2_bowler or b3_bowler
            if (not filter_athlete) or (selected_athlete in {b1_bowler, b2_bowler, b3_bowler}):
                out_row = {
                    "Game ID": int(game_id),
                    "Frame": 10,
                    "Points": "",
                    "Ball1": knocked[18],
                    "Ball2": knocked[19],
                    "Ball3": knocked[20],
                    "Pin Diagram": build_pin_diagram(
                        knocked[18], knocked[19], knocked[20],
                        row.get(98), row.get(99), row.get(100),
                    ),
                    "__Ball3 Leave": row.get(100),
                    "Game Type": game_type,
                    "__Game Date": game_date,
                    "__Game Order": int(game_id),
                }
                if include_bowler_metadata:
                    out_row.update(
                        {
                            "__Ball1 Bowler": b1_bowler,
                            "__Ball2 Bowler": b2_bowler,
                            "__Ball3 Bowler": b3_bowler,
                        }
                    )
                if include_athlete:
                    out_row["Athlete"] = athlete
                if include_event:
                    out_row["Event"] = event
                rows.append(out_row)

    out = pd.DataFrame(rows, columns=cols)
    if out.empty:
        return out

    for ball_col in ("Ball1", "Ball2", "Ball3"):
        if ball_col in out.columns:
            numeric = pd.to_numeric(out[ball_col], errors="coerce")
            out[ball_col] = numeric.apply(lambda v: "" if pd.isna(v) else int(v))

    is_baker = out["Game Type"].astype(str).str.contains("baker", case=False, na=False)
    b1 = pd.to_numeric(out["Ball1"], errors="coerce")
    b2 = pd.to_numeric(out["Ball2"], errors="coerce")
    points = []
    for baker, x, y in zip(is_baker.tolist(), b1.tolist(), b2.tolist(), strict=False):
        if not baker or pd.isna(x):
            points.append("")
            continue
        if x == 10:
            points.append(20)
        elif not pd.isna(y) and (x + y == 10):
            points.append(int(10 + x))
        else:
            points.append(int(x + (0 if pd.isna(y) else y)))
    out["Points"] = points

    if team_vs_baker_view:
        display_cols = ["Points", "Ball1", "Ball2", "Ball3"]
        out[display_cols] = out[display_cols].astype(object)
        out.loc[is_baker, ["Ball1", "Ball2", "Ball3"]] = ""
        out.loc[~is_baker, "Points"] = ""

    sort_cols = ["Game ID", "Frame"] + (["Athlete"] if include_athlete else [])
    return out.sort_values(sort_cols, ascending=[True] * len(sort_cols)).reset_index(drop=True)


def _build_combined_ball_by_ball_detail_uncached(
    source_files: list[str],
    team_scope: str,
    selected_event: str,
    selected_athlete: str,
    include_event: bool = False,
    include_athlete: bool = False,
    team_vs_baker_view: bool = False,
    include_bowler_metadata: bool = False,
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for source_order, stored_name in enumerate(source_files):
        path = UPLOAD_DIR / stored_name
        if not path.exists():
            continue

        actual_athlete = selected_athlete

        detail = _build_ball_by_ball_detail(
            path.read_bytes(),
            selected_event=selected_event,
            selected_athlete=actual_athlete,
            include_event=include_event,
            include_athlete=include_athlete,
            team_vs_baker_view=team_vs_baker_view,
            include_bowler_metadata=include_bowler_metadata,
        )
        if detail.empty:
            continue

        source_key = stored_name.partition("__")[0][:12]
        detail["Game ID"] = source_key + ":" + detail["Game ID"].astype(str)
        detail["__Source Order"] = source_order
        if include_athlete:
            if actual_athlete != "All Athletes":
                detail["Athlete"] = selected_athlete
        frames.append(detail)

    if not frames:
        return pd.DataFrame()
    combined = pd.concat(frames, ignore_index=True)
    return sort_ball_by_ball_detail(combined, include_athlete=include_athlete)


@st.cache_data(show_spinner=False)
def _build_combined_ball_by_ball_detail(
    source_files: list[str],
    team_scope: str,
    selected_event: str,
    selected_athlete: str,
    include_event: bool = False,
    include_athlete: bool = False,
    team_vs_baker_view: bool = False,
    include_bowler_metadata: bool = False,
) -> pd.DataFrame:
    """Cache event detail including compact pin diagrams (presentation v2)."""
    return _build_combined_ball_by_ball_detail_uncached(
        source_files,
        team_scope,
        selected_event,
        selected_athlete,
        include_event,
        include_athlete,
        team_vs_baker_view,
        include_bowler_metadata,
    )


def _build_spare_attempt_detail(
    records: pd.DataFrame,
    frame_detail: pd.DataFrame,
    athlete: str,
    is_single: bool,
) -> pd.DataFrame:
    cols = [
        "Event",
        "Date",
        "Game Type",
        "Frame",
        "Pin Leave",
        "Ball1",
        "Ball2",
        "Ball3",
        "Split",
        "Result",
    ]
    section = records[
        (records["athlete"] == athlete)
        & (records["is_single"] == is_single)
        & records["count_attempt"]
    ].copy()
    if section.empty:
        return pd.DataFrame(columns=cols)

    balls = frame_detail[["Game ID", "Frame", "Game Type", "Ball1", "Ball2", "Ball3"]].drop_duplicates(
        subset=["Game ID", "Frame"]
    )
    section = section.merge(
        balls,
        left_on=["game_id", "frame"],
        right_on=["Game ID", "Frame"],
        how="left",
    )
    section["Event"] = section["event"].fillna("").astype(str)
    section["Date"] = section["game_date"].fillna("").astype(str)
    section["Pin Leave"] = section["pin_leave"].fillna("").astype(str)
    section["Split"] = section["split"].map({True: "Yes", False: "No"})
    section["Result"] = section["made"].map({True: "Made", False: "Missed"})
    section["__date"] = pd.to_datetime(section["game_date"], errors="coerce")
    section = section.sort_values(["__date", "game_id", "frame"], na_position="last")
    return section[cols].reset_index(drop=True)


def _render_table_html(
    df: pd.DataFrame,
    *,
    color_make_pct: bool = False,
    make_pct_thresholds: tuple[float, float] = (0.9, 0.8),
    color_pct_columns: dict[str, tuple[float, float]] | None = None,
    color_statistic: bool = False,
    compact: bool = False,
) -> str:
    if df.empty:
        return "<p>No data available.</p>"

    view = df.copy()

    for col in view.columns:
        if str(col) in {"Average", "AVG"}:
            view[col] = view[col].apply(lambda v: "" if pd.isna(v) else f"{v:.2f}")
        elif str(col) in {"Baker Avg", "BKR Avg"}:
            view[col] = view[col].apply(lambda v: "" if pd.isna(v) else f"{v:.1f}")
        elif re.fullmatch(r"Game \d+", str(col)):
            view[col] = view[col].apply(
                lambda v: "" if pd.isna(v) else str(int(v)) if float(v).is_integer() else str(v)
            )
        elif str(col).endswith("%"):
            view[col] = view[col].apply(lambda v: "" if pd.isna(v) else f"{v:.2%}")

    pct_thresholds = dict(color_pct_columns or {})
    html_columns: set[str] = set()
    if color_make_pct:
        pct_thresholds["Make %"] = make_pct_thresholds

    def colorize(value: str, raw_value: object, thresholds: tuple[float, float]) -> str:
        if value == "" or raw_value is None or pd.isna(raw_value):
            return ""
        green_threshold, yellow_threshold = thresholds
        if raw_value >= green_threshold:
            bg = "#C6EFCE"
        elif raw_value >= yellow_threshold:
            bg = "#FFEB9C"
        else:
            bg = "#FFC7CE"
        return f"<span style='background-color:{bg};display:block;padding:0.1rem 0.2rem;border-radius:2px'>{value}</span>"

    for column, thresholds in pct_thresholds.items():
        if column not in view.columns:
            continue
        view[column] = [
            colorize(formatted, raw, thresholds)
            for formatted, raw in zip(view[column].tolist(), df[column].tolist(), strict=False)
        ]
        html_columns.add(column)

    if color_statistic and "Statistic" in view.columns:
        view["Statistic"] = view["Statistic"].apply(render_statistic_chips)
        html_columns.add("Statistic")

    if "Pin Diagram" in view.columns:
        view["Pin Diagram"] = view["Pin Diagram"].apply(render_pin_diagram)
        html_columns.add("Pin Diagram")

    table_classes = "summary-table compact-table" if compact else "summary-table"
    if color_statistic:
        table_classes += " frame-detail-table"
    if html_columns:
        for column in view.columns:
            if column in html_columns:
                continue
            view[column] = view[column].apply(
                lambda value: html_escape(value) if isinstance(value, str) else value
            )
        table_html = view.to_html(index=False, classes=table_classes, border=0, escape=False)
    else:
        table_html = view.to_html(index=False, classes=table_classes, border=0, escape=True)

    if color_statistic:
        table_html = table_html.replace("<th>Game Type</th>", "<th>Game<br>Type</th>")
        table_html = table_html.replace("<th>Pin Diagram</th>", "<th>Pin<br>Diagram</th>")

    wrap_classes = "summary-wrap compact-table-wrap" if compact else "summary-wrap"

    return f"""
<style>
.summary-wrap {{
  width: calc(100% + 50px);
  max-width: calc(100vw - 2rem);
}}
.summary-table {{
  width: 100%;
  table-layout: auto;
  border-collapse: collapse;
  font-size: 0.88rem;
}}
.summary-wrap.compact-table-wrap {{
  width: fit-content;
  max-width: 100%;
  overflow-x: auto;
}}
.summary-table.compact-table {{
  width: auto;
}}
.summary-table th, .summary-table td {{
  border: 1px solid #d9d9d9;
  padding: 0.4rem 0.5rem;
  white-space: nowrap;
  word-break: normal;
  vertical-align: top;
  text-align: center;
}}
.summary-table th {{
  font-weight: 600;
}}
.summary-table th:first-child, .summary-table td:first-child {{
  text-align: left;
}}
.summary-table.frame-detail-table {{
  font-size: 0.82rem;
}}
.summary-table.frame-detail-table th, .summary-table.frame-detail-table td {{
  padding: 0.3rem 0.25rem;
}}
.summary-table.frame-detail-table th {{
  white-space: normal;
  vertical-align: middle;
}}
</style>
<div class=\"{wrap_classes}\">
{table_html}
</div>
"""



def _render_team_baker_detail(detail: pd.DataFrame) -> None:
    st.caption("Pins: green = Ball 1 down; yellow = Ball 2 down; red = still standing; "
               "gray = not determined or no second ball. Text below the pins shows the leave after the first ball of that rack.")
    team_detail, baker_detail = split_team_baker_detail(detail.drop(columns=["Points"], errors="ignore"))
    team_column, baker_column = st.columns(2)
    with team_column:
        st.caption("Team")
        st.markdown(
            _render_table_html(
                team_detail,
                color_make_pct=False,
                color_statistic=True,
                compact=True,
            ),
            unsafe_allow_html=True,
        )
    with baker_column:
        st.caption("Baker")
        st.markdown(
            _render_table_html(
                baker_detail,
                color_make_pct=False,
                color_statistic=True,
                compact=True,
            ),
            unsafe_allow_html=True,
        )


def _filter_events(frame: pd.DataFrame | None, events: tuple[str, ...]) -> pd.DataFrame:
    if frame is None or frame.empty or not events:
        return pd.DataFrame() if frame is None else frame
    return frame[frame["event"].isin(events)].copy()


def _load_raw_report_frames(
    database: AppDatabase,
    processed_revision: str,
    source_files: tuple[str, ...],
    events: tuple[str, ...] = (),
    athletes: tuple[str, ...] = (),
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    dataset = _cached_raw_datasets(
        database,
        processed_revision,
        source_files,
        events,
        athletes,
    )
    return (
        dataset.records,
        dataset.frame_attempts,
        dataset.baker_frames,
        dataset.team_games,
    )


def _build_all_event_pdf_zip(
    database: AppDatabase,
    processed_revision: str,
    source_files: tuple[str, ...],
    team: str,
) -> bytes:
    records, frame_attempts, baker_frames, team_games = _load_raw_report_frames(
        database,
        processed_revision,
        source_files,
    )
    return build_athlete_pdf_reports_zip(
        team,
        records,
        frame_attempts,
        baker_frames,
        team_games,
    )


def _build_event_pdf_zip(
    database: AppDatabase,
    processed_revision: str,
    source_files: tuple[str, ...],
    team: str,
    event: str,
) -> bytes:
    records, frame_attempts, baker_frames, team_games = _load_raw_report_frames(
        database,
        processed_revision,
        source_files,
        (event,),
    )
    pdf_style_version = "event-filename-v3"
    del pdf_style_version
    frame_details: dict[str, pd.DataFrame] = {}
    for athlete in pdf_athlete_names(records, frame_attempts, baker_frames, team_games):
        detail = _build_combined_ball_by_ball_detail_uncached(
            list(source_files),
            team,
            selected_event=event,
            selected_athlete=athlete,
            include_bowler_metadata=True,
        )
        detail = add_statistic_classification(detail, records, frame_attempts, athlete)
        if "Game ID" in detail.columns:
            detail = detail.drop(columns=["Game ID"])
        if "Game Type" in detail.columns and "Frame" in detail.columns:
            display_columns = detail.columns.tolist()
            display_columns.remove("Game Type")
            display_columns.insert(display_columns.index("Frame"), "Game Type")
            detail = detail[display_columns]
        frame_details[athlete] = detail

    return build_athlete_pdf_reports_zip(
        team,
        records,
        frame_attempts,
        baker_frames,
        team_games,
        event=event,
        frame_details=frame_details,
    )


def _build_individual_pdf(
    database: AppDatabase,
    processed_revision: str,
    source_files: tuple[str, ...],
    team: str,
    event: str,
    athlete: str,
) -> bytes:
    report_event = None if event == "All Events" else event
    events = (report_event,) if report_event else ()
    records, frame_attempts, baker_frames, team_games = _load_raw_report_frames(
        database,
        processed_revision,
        source_files,
        events,
        (athlete,),
    )
    frame_detail = None
    if report_event:
        frame_detail = _build_combined_ball_by_ball_detail_uncached(
            list(source_files),
            team,
            selected_event=report_event,
            selected_athlete=athlete,
            include_bowler_metadata=True,
        )
        frame_detail = add_statistic_classification(
            frame_detail,
            records,
            frame_attempts,
            athlete,
        )
        if "Game ID" in frame_detail.columns:
            frame_detail = frame_detail.drop(columns=["Game ID"])
        if "Game Type" in frame_detail.columns and "Frame" in frame_detail.columns:
            display_columns = frame_detail.columns.tolist()
            display_columns.remove("Game Type")
            display_columns.insert(display_columns.index("Frame"), "Game Type")
            frame_detail = frame_detail[display_columns]

    return build_athlete_report_pdf(
        athlete,
        team,
        records,
        frame_attempts,
        baker_frames,
        team_games,
        event=report_event,
        frame_detail=frame_detail,
    )


summary_rows = st.session_state.get("summary_rows")
if summary_rows is not None:
    statistics_header_slot = st.empty()
    selected_single_thresholds = single_pin_thresholds(
        st.session_state.get("team_scope", team_scope)
    )

    team_games = st.session_state.get("team_games")
    leave_rows = st.session_state.get("leave_rows")
    if summary_rows is not None and not summary_rows.empty:
        event_table = summary_rows[["event", "event_date"]].dropna(subset=["event"]).copy()
        event_table["event"] = event_table["event"].astype(str)
        event_table["__date"] = pd.to_datetime(
            event_table["event_date"], errors="coerce", format="mixed"
        )
        event_order = (
            event_table.groupby("event", dropna=False)["__date"]
            .min()
            .reset_index()
            .sort_values(["__date", "event"], ascending=[True, True], na_position="last")
        )
        event_values = event_order["event"].tolist()
    else:
        event_values = []
    athlete_names: set[str] = (
        set(summary_rows["athlete"].dropna().astype(str))
        if summary_rows is not None and not summary_rows.empty
        else set()
    )
    athlete_values_all = sorted(athlete_names)
    athlete_options = ["All Athletes"] + athlete_values_all
    previous_event_filter = st.session_state.pop("event_filter", None)
    if "event_filter_multi" not in st.session_state:
        st.session_state["event_filter_multi"] = (
            [previous_event_filter]
            if previous_event_filter in event_values
            else []
        )
    else:
        st.session_state["event_filter_multi"] = [
            event
            for event in st.session_state["event_filter_multi"]
            if event in event_values
        ]
    if st.session_state.get("athlete_filter") not in athlete_options:
        st.session_state["athlete_filter"] = "All Athletes"

    col_team, col_event, col_squad, col_athlete = st.columns(4)
    with col_team:
        st.selectbox("Men/Women filter", team_options, key="team_data_scope")
    with col_event:
        selected_events = st.multiselect(
            "Event filter",
            event_values,
            key="event_filter_multi",
            placeholder="All Events",
            help="Leave empty for all events, or select one or more events.",
        )
    with col_squad:
        st.selectbox("Team filter", squad_options, key="squad_data_scope")
    with col_athlete:
        selected_athlete = st.selectbox("Athlete preview", athlete_options, key="athlete_filter")
    athlete_filter = None if selected_athlete == "All Athletes" else selected_athlete
    all_events_selected = not selected_events
    single_event_selected = len(selected_events) == 1
    selected_event = selected_events[0] if single_event_selected else "All Events"

    selected_event_tuple = tuple(selected_events)
    team_games_event = _filter_events(team_games, selected_event_tuple)
    summary_rows_event = _filter_events(summary_rows, selected_event_tuple)
    leave_rows_event = _filter_events(leave_rows, selected_event_tuple)

    report_source_files = tuple(st.session_state.get("source_files", []))
    if all_events_selected:
        pdf_zip_data = lambda: _build_all_event_pdf_zip(
            database,
            processed_dataset_revision,
            report_source_files,
            team_scope,
        )
        download_help = "Download athlete PDF reports for all events"
    elif single_event_selected:
        pdf_zip_data = lambda: _build_event_pdf_zip(
            database,
            processed_dataset_revision,
            report_source_files,
            team_scope,
            selected_event,
        )
        download_help = f"Download athlete PDF reports for {selected_event}"
    else:
        pdf_zip_data = None
        download_help = ""

    group_by_event_for_athlete = athlete_filter is not None
    summary_preview = _build_summary_preview_from_aggregates(
        summary_rows_event,
        athlete_filter=athlete_filter,
        group_by_event_for_athlete=group_by_event_for_athlete,
        include_total_row=True,
    )
    if single_event_selected:
        summary_preview = add_team_game_score_columns(
            summary_preview,
            team_games_event,
            athlete_filter=athlete_filter,
        )
    if athlete_filter is None:
        summary_preview = add_summary_rankings(summary_preview, summary_rows_event)

    with statistics_header_slot.container():
        statistics_title_col, statistics_download_col = st.columns([3, 1])
        with statistics_title_col:
            st.subheader("Bowler Statistics")
        with statistics_download_col:
            individual_pdf_data = None
            if athlete_filter is not None and (all_events_selected or single_event_selected):
                individual_pdf_data = lambda: _build_individual_pdf(
                    database,
                    processed_dataset_revision,
                    report_source_files,
                    team_scope,
                    selected_event,
                    athlete_filter,
                )
            download_columns = st.columns(4 if current_user.is_admin else 3)
            individual_col, excel_col, bulk_col = download_columns[:3]
            with individual_col:
                if individual_pdf_data is not None:
                    report_event = selected_event if single_event_selected else None
                    st.download_button(
                        label=f"Download PDF for {athlete_filter}",
                        data=individual_pdf_data,
                        file_name=athlete_report_filename(athlete_filter, report_event),
                        mime="application/pdf",
                        icon=":material/picture_as_pdf:",
                        help=f"Download the PDF report for {athlete_filter}",
                        on_click="ignore",
                    )
            with excel_col:
                if single_event_selected:
                    st.download_button(
                        label=f"Download {selected_event} Overall Summary as Excel",
                        data=lambda: build_summary_workbook(
                            summary_preview,
                            team_scope,
                            selected_event,
                        ),
                        file_name=_summary_excel_filename(team_scope, selected_event),
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        icon=":material/table_view:",
                        help=f"Download the displayed Overall Summary for {selected_event}",
                        on_click="ignore",
                    )
            with bulk_col:
                if pdf_zip_data is not None:
                    st.download_button(
                        label=f"Download Athlete PDF Reports - {selected_event}",
                        data=pdf_zip_data,
                        file_name=_download_filename(team_scope, selected_event),
                        mime="application/zip",
                        icon=":material/folder_zip:",
                        help=download_help,
                        on_click="ignore",
                    )
            if current_user.is_admin:
                with download_columns[3]:
                    if st.button(
                        "Email", icon=":material/mail:",
                        help="Prepare a copyable tournament email. Select exactly one event first.",
                        disabled=not single_event_selected,
                        key="prepare_tournament_email",
                    ):
                        _prepare_tournament_email(saved_files, selected_event, team_scope, database, current_user)

    if athlete_filter is not None:
        st.caption(f"Summary rows are grouped by event for {athlete_filter}.")
    if athlete_filter is None:
        summary_title_col, summary_width_col = st.columns([3, 1])
        with summary_title_col:
            st.markdown("**Overall Summary**")
        with summary_width_col:
            summary_expanded = st.session_state.get("summary_expanded", False)
            st.button(
                "Collapse width" if summary_expanded else "Expand width",
                icon=":material/close_fullscreen:" if summary_expanded else ":material/open_in_full:",
                help="Switch between the standard and full-width desktop report layout.",
                on_click=_toggle_summary_width,
                key="toggle_summary_width",
            )
    else:
        st.markdown("**Overall Summary**")
    if athlete_filter is None:
        st.caption(
            "Ranks compare athletes within the current team and event filters (1 = best). "
            "Rank uses the sum of SP, MP, STR, BKR, and AVG ranks (lowest sum wins). "
            "Ties share a rank; all five metrics are required for an overall rank."
        )
    if summary_preview.empty:
        st.info("No summary data available.")
    else:
        summary_grid, summary_grid_options = build_summary_grid(
            summary_preview,
            selected_single_thresholds,
        )
        with st.container(width=summary_container_width(
            summary_grid_options, athlete_detail=athlete_filter is not None,
        )):
            AgGrid(
                summary_grid,
                gridOptions=summary_grid_options,
                height=summary_grid_height(summary_grid, summary_grid_options),
                allow_unsafe_jscode=True,
                enable_enterprise_modules=False,
                update_on=[],
                server_sync_strategy="server_wins",
                theme="streamlit",
                key="athlete_summary_table_explicit_height_v3" if athlete_filter is not None else "overall_summary_table_explicit_height_v4",
                custom_css=summary_grid_css(athlete_detail=athlete_filter is not None),
            )

    if not summary_rows_event.empty:
        single_event_mode = single_event_selected
        single_attempt_detail = pd.DataFrame()
        multi_attempt_detail = pd.DataFrame()
        strike_attempt_detail = pd.DataFrame()
        if athlete_filter is not None and SHOW_ATTEMPT_DETAIL:
            records_event, frame_attempts_event, _, _ = _load_raw_report_frames(
                database,
                processed_dataset_revision,
                report_source_files,
                selected_event_tuple,
                (athlete_filter,),
            )
            strike_attempt_detail = _build_strike_attempt_detail(frame_attempts_event, athlete_filter)
            all_frame_detail = _build_combined_ball_by_ball_detail(
                st.session_state.get("source_files", []),
                st.session_state.get("team_scope", ALL_TEAMS),
                selected_event="All Events",
                selected_athlete="All Athletes",
            )
            single_attempt_detail = _build_spare_attempt_detail(
                records_event,
                all_frame_detail,
                athlete_filter,
                is_single=True,
            )
            multi_attempt_detail = _build_spare_attempt_detail(
                records_event,
                all_frame_detail,
                athlete_filter,
                is_single=False,
            )

        if single_event_mode:
            single_all = _build_leave_preview_all_from_aggregates(
                leave_rows_event, athlete_filter, is_single=True
            )
            multi_all = _build_leave_preview_all_from_aggregates(
                leave_rows_event, athlete_filter, is_single=False
            )
        else:
            single_common, single_rare = _build_leave_preview_from_aggregates(
                leave_rows_event, athlete_filter, is_single=True
            )
            multi_common, multi_rare = _build_leave_preview_from_aggregates(
                leave_rows_event, athlete_filter, is_single=False
            )

        if SHOW_ATTEMPT_DETAIL:
            tab_single, tab_multi, tab_strike = st.tabs(["Single Pin", "Multi Pin", "Strike"])
            with tab_single:
                if single_event_mode:
                    st.caption("All combinations (single event)")
                    st.markdown(
                        _render_table_html(
                            single_all,
                            color_make_pct=True,
                            make_pct_thresholds=selected_single_thresholds,
                        ),
                        unsafe_allow_html=True,
                    )
                else:
                    st.caption(_common_combinations_caption(single_common, single_rare))
                    st.markdown(
                        _render_table_html(
                            single_common,
                            color_make_pct=True,
                            make_pct_thresholds=selected_single_thresholds,
                        ),
                        unsafe_allow_html=True,
                    )
                    if not single_rare.empty:
                        with st.expander(
                            _rare_combinations_label("Single Pin", single_common, single_rare),
                            expanded=False,
                        ):
                            st.markdown(
                                _render_table_html(
                                    single_rare,
                                    color_make_pct=True,
                                    make_pct_thresholds=selected_single_thresholds,
                                ),
                                unsafe_allow_html=True,
                            )
                if athlete_filter is not None:
                    with st.expander("View single-pin attempt detail"):
                        st.markdown(_render_table_html(single_attempt_detail), unsafe_allow_html=True)
            with tab_multi:
                if single_event_mode:
                    st.caption("All combinations (single event)")
                    st.markdown(
                        _render_table_html(
                            multi_all,
                            color_make_pct=True,
                            make_pct_thresholds=MULTI_PIN_THRESHOLDS,
                        ),
                        unsafe_allow_html=True,
                    )
                else:
                    st.caption(_common_combinations_caption(multi_common, multi_rare))
                    st.markdown(
                        _render_table_html(
                            multi_common,
                            color_make_pct=True,
                            make_pct_thresholds=MULTI_PIN_THRESHOLDS,
                        ),
                        unsafe_allow_html=True,
                    )
                    if not multi_rare.empty:
                        with st.expander(
                            _rare_combinations_label("Multi Pin", multi_common, multi_rare),
                            expanded=False,
                        ):
                            st.markdown(
                                _render_table_html(
                                    multi_rare,
                                    color_make_pct=True,
                                    make_pct_thresholds=MULTI_PIN_THRESHOLDS,
                                ),
                                unsafe_allow_html=True,
                            )
                if athlete_filter is not None:
                    with st.expander("View multi-pin attempt detail"):
                        st.caption("Only attempts counted by the Option 1 split rule are shown.")
                        st.markdown(_render_table_html(multi_attempt_detail), unsafe_allow_html=True)
            with tab_strike:
                if athlete_filter is None:
                    st.caption("Select an athlete to view strike attempt detail.")
                else:
                    with st.expander("View strike attempt detail"):
                        st.caption(
                            "Ball 3 counts as a strike attempt only after two strikes or a spare, and only when Ball 3 is a strike."
                        )
                        st.markdown(_render_table_html(strike_attempt_detail), unsafe_allow_html=True)
        else:
            if single_event_mode:
                single_col, multi_col = st.columns(2)
                rare_col = None
            elif single_rare.empty and multi_rare.empty:
                single_col, multi_col = st.columns(2)
                rare_col = None
            else:
                single_col, multi_col, rare_col = st.columns(3)

            with single_col:
                st.markdown("**Single Pin**")
                if single_event_mode:
                    st.caption("All combinations (single event)")
                    st.markdown(
                        _render_table_html(
                            single_all,
                            color_make_pct=True,
                            make_pct_thresholds=selected_single_thresholds,
                            compact=True,
                        ),
                        unsafe_allow_html=True,
                    )
                else:
                    st.caption(_common_combinations_caption(single_common, single_rare))
                    st.markdown(
                        _render_table_html(
                            single_common,
                            color_make_pct=True,
                            make_pct_thresholds=selected_single_thresholds,
                            compact=True,
                        ),
                        unsafe_allow_html=True,
                    )
            with multi_col:
                st.markdown("**Multi Pin**")
                if single_event_mode:
                    st.caption("All combinations (single event)")
                    st.markdown(
                        _render_table_html(
                            multi_all,
                            color_make_pct=True,
                            make_pct_thresholds=MULTI_PIN_THRESHOLDS,
                            compact=True,
                        ),
                        unsafe_allow_html=True,
                    )
                else:
                    st.caption(_common_combinations_caption(multi_common, multi_rare))
                    st.markdown(
                        _render_table_html(
                            multi_common,
                            color_make_pct=True,
                            make_pct_thresholds=MULTI_PIN_THRESHOLDS,
                            compact=True,
                        ),
                        unsafe_allow_html=True,
                    )

            if rare_col is not None:
                with rare_col:
                    st.markdown("**Rare Combinations**")
                    if not single_rare.empty:
                        with st.expander(
                            _rare_combinations_label("Single Pin", single_common, single_rare),
                            expanded=False,
                        ):
                            st.markdown(
                                _render_table_html(
                                    single_rare,
                                    color_make_pct=True,
                                    make_pct_thresholds=selected_single_thresholds,
                                    compact=True,
                                ),
                                unsafe_allow_html=True,
                            )
                    if not multi_rare.empty:
                        with st.expander(
                            _rare_combinations_label("Multi Pin", multi_common, multi_rare),
                            expanded=False,
                        ):
                            st.markdown(
                                _render_table_html(
                                    multi_rare,
                                    color_make_pct=True,
                                    make_pct_thresholds=MULTI_PIN_THRESHOLDS,
                                    compact=True,
                                ),
                                unsafe_allow_html=True,
                            )

        if single_event_selected and athlete_filter is not None:
            st.markdown("**Ball-by-Ball Detail**")
            records_event, frame_attempts_event, _, _ = _load_raw_report_frames(
                database,
                processed_dataset_revision,
                report_source_files,
                (selected_event,),
                (athlete_filter,),
            )
            ball_detail = _build_combined_ball_by_ball_detail(
                st.session_state.get("source_files", []),
                st.session_state.get("team_scope", ALL_TEAMS),
                selected_event=selected_event,
                selected_athlete=athlete_filter,
                include_bowler_metadata=True,
            )
            ball_detail = add_statistic_classification(
                ball_detail,
                records_event,
                frame_attempts_event,
                athlete_filter,
            )
            if "Game ID" in ball_detail.columns:
                ball_detail = ball_detail.drop(columns=["Game ID"])
            if "Game Type" in ball_detail.columns and "Frame" in ball_detail.columns:
                display_columns = ball_detail.columns.tolist()
                display_columns.remove("Game Type")
                display_columns.insert(display_columns.index("Frame"), "Game Type")
                ball_detail = ball_detail[display_columns]
            _render_team_baker_detail(ball_detail)
    else:
        st.info("No records found for the selected event.")

    if athlete_filter is None:
        with st.expander("Trending Now", expanded=False):
            trends = build_trends(summary_rows, selected_event_tuple)
            st.caption(
                "Each athlete's last 3 tournaments vs. all their earlier tournaments. "
                "Weighted by attempts, games, or Baker frames; coaching signals, not statistical conclusions."
            )
            if selected_events:
                st.caption(
                    "For athletes in the selected events, using history through the latest selected event date. "
                    "Earlier tournaments remain included for comparison."
                )
            for title, items in (
                ("Heating up!", trends.improving),
                ("Cooling off", trends.declining),
            ):
                if title == "Cooling off":
                    st.divider()
                st.subheader(title)
                if not items:
                    st.caption("No qualifying changes with enough history and attempts.")
                for item in items:
                    st.markdown(f"**{html_escape(item.athlete)}**")
                    rising = sum(change.delta > 0 for change in item.changes)
                    falling = len(item.changes) - rising
                    st.caption(f"{rising} improving / {falling} declining metrics")
                    for change in item.changes:
                        st.write(change.describe())
                    st.caption("Recent tournaments: " + " / ".join(item.events))
            st.divider()
            st.caption(
                f"{trends.evaluated} athletes evaluated; {trends.insufficient} need more comparable history or attempts. "
                f"{trends.undated_events} events without usable dates excluded. Up to 5 athletes per list."
            )
            st.markdown("**How trends are identified**")
            st.caption(
                "At least 4 dated tournaments are required: the latest 3 and at least 1 earlier. "
                "A metric must appear in at least 2 recent tournaments. Minimum volume in BOTH periods: "
                "SP 10 attempts, MP 15 attempts, strikes 30 attempts, team average 3 games, "
                "Baker average 10 frames. Missing metrics are not treated as zero results."
            )
            st.caption(
                "Callout cutoffs: SP 5 percentage points, MP 10 points, strikes 5 points, "
                "team average 10 pins, Baker average 1 point per frame. "
                "Lists rank the combined size of qualifying changes relative to these cutoffs. "
                "Each athlete appears only in the direction with more qualifying metrics; "
                "ties are omitted. Opposing changes remain visible for context."
            )
