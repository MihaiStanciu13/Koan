import asyncio
import logging
import os
from datetime import datetime
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from dotenv import load_dotenv
from calendar_common import local_day_bounds_utc, summarize_intervals, unavailable

load_dotenv()
logger = logging.getLogger(__name__)

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI")
SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]


def create_oauth_flow() -> Flow:
    client_config = {
        "web": {
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [GOOGLE_REDIRECT_URI],
        }
    }
    flow = Flow.from_client_config(client_config, scopes=SCOPES)
    flow.redirect_uri = GOOGLE_REDIRECT_URI
    return flow


def get_auth_url(state: str) -> str:
    flow = create_oauth_flow()
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
        state=state
    )
    return auth_url


async def exchange_code_for_tokens(code: str) -> dict:
    flow = create_oauth_flow()
    await asyncio.to_thread(flow.fetch_token, code=code)
    credentials = flow.credentials
    return {
        "access_token": credentials.token,
        "refresh_token": credentials.refresh_token,
        "token_expiry": credentials.expiry.isoformat() if credentials.expiry else None,
    }


def _build_credentials(access_token: str, refresh_token: str) -> Credentials:
    return Credentials(
        token=access_token,
        refresh_token=refresh_token or None,
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        token_uri="https://oauth2.googleapis.com/token",
    )


def _fetch_events_sync(credentials: Credentials, time_min: str, time_max: str) -> list:
    """Blocking Google API call — always run via asyncio.to_thread."""
    service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
    result = service.events().list(
        calendarId="primary",
        timeMin=time_min,
        timeMax=time_max,
        singleEvents=True,
        orderBy="startTime",
    ).execute()
    return result.get("items", [])


def _is_attended(event: dict) -> bool:
    if event.get("status") == "cancelled" or event.get("transparency") == "transparent":
        return False
    for a in event.get("attendees", []) or []:
        if a.get("self") and a.get("responseStatus") == "declined":
            return False
    return True


async def get_meeting_density_for_user(db, user: dict) -> dict:
    """Today's (local day) meeting load for a user with Google Calendar connected.

    Refreshes the access token when needed and stores the new one. Returns
    calendar_common.unavailable() when the calendar cannot be read.
    """
    access_token = user.get("google_calendar_token")
    if not access_token:
        return unavailable()
    prefs = await db.preferences.find_one({"user_id": user["id"]}) or {}
    start, end = local_day_bounds_utc(prefs.get("tz_offset", 0))
    credentials = _build_credentials(access_token, user.get("google_calendar_refresh_token", ""))
    try:
        events = await asyncio.to_thread(
            _fetch_events_sync, credentials, start.isoformat(), end.isoformat()
        )
    except Exception as e:
        logger.warning(f"Google Calendar fetch failed: {type(e).__name__}")
        return unavailable()

    # google-auth refreshes an expired token transparently; persist the new one
    # so we don't refresh on every request.
    if credentials.token and credentials.token != access_token:
        await db.users.update_one(
            {"id": user["id"]}, {"$set": {"google_calendar_token": credentials.token}}
        )

    intervals = []
    for event in events:
        if not _is_attended(event):
            continue
        s_raw = event.get("start", {}).get("dateTime")
        e_raw = event.get("end", {}).get("dateTime")
        if not s_raw or not e_raw:
            continue  # all-day events are not meetings
        intervals.append((
            datetime.fromisoformat(s_raw.replace("Z", "+00:00")),
            datetime.fromisoformat(e_raw.replace("Z", "+00:00")),
        ))
    return {"available": True, **summarize_intervals(intervals)}
