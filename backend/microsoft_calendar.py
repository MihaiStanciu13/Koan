import asyncio
import logging
import os
from datetime import datetime, timezone

import httpx
import msal
from dotenv import load_dotenv

from calendar_common import local_day_bounds_utc, summarize_intervals, unavailable

load_dotenv()
logger = logging.getLogger(__name__)

CLIENT_ID = os.getenv("MICROSOFT_CLIENT_ID")
CLIENT_SECRET = os.getenv("MICROSOFT_CLIENT_SECRET")
TENANT_ID = os.getenv("MICROSOFT_TENANT_ID")
REDIRECT_URI = os.getenv("MICROSOFT_REDIRECT_URI")
SCOPES = ["Calendars.Read", "User.Read"]
AUTHORITY = "https://login.microsoftonline.com/common"


def get_auth_url(state: str) -> str:
    app = msal.ConfidentialClientApplication(
        CLIENT_ID,
        authority=AUTHORITY,
        client_credential=CLIENT_SECRET,
    )
    auth_url = app.get_authorization_request_url(
        SCOPES,
        redirect_uri=REDIRECT_URI,
        state=state,
    )
    return auth_url


async def exchange_code_for_tokens(code: str) -> dict:
    app = msal.ConfidentialClientApplication(
        CLIENT_ID,
        authority=AUTHORITY,
        client_credential=CLIENT_SECRET,
    )
    result = await asyncio.to_thread(
        app.acquire_token_by_authorization_code,
        code,
        scopes=SCOPES,
        redirect_uri=REDIRECT_URI,
    )
    if "error" in result:
        raise Exception(f"Token exchange failed: {result.get('error_description')}")
    return {
        "access_token": result["access_token"],
        "refresh_token": result.get("refresh_token", ""),
    }


def _refresh_sync(refresh_token: str) -> dict:
    app = msal.ConfidentialClientApplication(
        CLIENT_ID, authority=AUTHORITY, client_credential=CLIENT_SECRET,
    )
    return app.acquire_token_by_refresh_token(refresh_token, scopes=SCOPES)


async def _graph_calendar_view(access_token: str, start: str, end: str) -> httpx.Response:
    async with httpx.AsyncClient(timeout=15.0) as client:
        return await client.get(
            "https://graph.microsoft.com/v1.0/me/calendarView",
            headers={
                "Authorization": f"Bearer {access_token}",
                # Return start/end in UTC so parsing is unambiguous.
                "Prefer": 'outlook.timezone="UTC"',
            },
            params={
                "startDateTime": start,
                "endDateTime": end,
                "$orderby": "start/dateTime",
                "$select": "start,end,isAllDay,isCancelled,showAs,responseStatus",
                "$top": "100",
            },
        )


async def get_meeting_density_for_user(db, user: dict) -> dict:
    """Today's (local day) meeting load for a user with Microsoft 365 connected.

    Access tokens last ~1 hour. On 401 the token is refreshed with the stored
    refresh token, saved, and the request retried once. Before this, the
    integration silently reported an empty day after the first hour.
    """
    access_token = user.get("microsoft_access_token")
    if not access_token:
        return unavailable()
    prefs = await db.preferences.find_one({"user_id": user["id"]}) or {}
    start, end = local_day_bounds_utc(prefs.get("tz_offset", 0))
    start_s = start.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_s = end.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        resp = await _graph_calendar_view(access_token, start_s, end_s)
        if resp.status_code == 401 and user.get("microsoft_refresh_token"):
            result = await asyncio.to_thread(_refresh_sync, user["microsoft_refresh_token"])
            if "access_token" not in result:
                logger.warning("Microsoft token refresh failed; reconnect required")
                return unavailable()
            update = {"microsoft_access_token": result["access_token"]}
            if result.get("refresh_token"):
                update["microsoft_refresh_token"] = result["refresh_token"]
            await db.users.update_one({"id": user["id"]}, {"$set": update})
            resp = await _graph_calendar_view(result["access_token"], start_s, end_s)
        if resp.status_code != 200:
            logger.warning(f"Microsoft Graph calendarView returned {resp.status_code}")
            return unavailable()
        events = resp.json().get("value", [])
    except Exception as e:
        logger.warning(f"Microsoft calendar fetch failed: {type(e).__name__}")
        return unavailable()

    intervals = []
    for event in events:
        if event.get("isAllDay") or event.get("isCancelled") or event.get("showAs") == "free":
            continue
        if (event.get("responseStatus") or {}).get("response") == "declined":
            continue
        s_raw = (event.get("start") or {}).get("dateTime")
        e_raw = (event.get("end") or {}).get("dateTime")
        if not s_raw or not e_raw:
            continue
        intervals.append((_parse_graph_utc(s_raw), _parse_graph_utc(e_raw)))
    return {"available": True, **summarize_intervals(intervals)}


def _parse_graph_utc(raw: str) -> datetime:
    """Graph returns e.g. '2026-12-12T09:00:00.0000000' (7 fractional digits)
    in the zone requested via Prefer (UTC here)."""
    base = raw.rstrip("Z").split(".")[0]
    return datetime.fromisoformat(base).replace(tzinfo=timezone.utc)
