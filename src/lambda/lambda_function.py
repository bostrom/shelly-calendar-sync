"""
AWS Lambda: Google Calendar (secret iCal URL) -> compact on/off intervals for a Shelly script.

Returns JSON like {"i": [[start_unix, end_unix], ...]} for the next LOOKAHEAD_HOURS,
with overlapping events merged. Times are unix seconds, so time zones don't matter on the plug.

Environment variables:
  ICS_URL          Google Calendar > Settings > (calendar) > "Secret address in iCal format"
  TOKEN            any long random string; the plug sends it as ?token=...
  KEYWORD          optional; only events whose title contains this (case-insensitive)
  TZ_NAME          zone for all-day / floating events (default Europe/Helsinki)
  LOOKAHEAD_HOURS  default 48
  ALL_DAY_EVENTS   "ignore" (default) or "include"

Runtime: Python 3.12/3.13. Dependencies (pure Python) go in the zip, see bin/deploy.sh.
"""

import datetime as dt
import hmac
import json
import os
import urllib.request
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events

ICS_URL = os.environ.get("ICS_URL", "")
TOKEN = os.environ.get("TOKEN", "")
KEYWORD = os.environ.get("KEYWORD", "").lower()
TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Helsinki"))
LOOKAHEAD_HOURS = int(os.environ.get("LOOKAHEAD_HOURS", "48"))
ALL_DAY_EVENTS = os.environ.get("ALL_DAY_EVENTS", "ignore")
MAX_INTERVALS = 20  # keeps the response small for the plug


def lambda_handler(event, context):
    params = (event or {}).get("queryStringParameters") or {}
    if not TOKEN or not hmac.compare_digest(params.get("token", ""), TOKEN):
        return {"statusCode": 403, "body": "forbidden"}

    now = dt.datetime.now(dt.timezone.utc)
    try:
        cal = fetch_calendar()
    except Exception as e:  # network error, bad ICS, Google hiccup: plug keeps its last copy
        print(f"calendar fetch failed: {e!r}")
        return {"statusCode": 502, "body": "calendar unavailable"}

    intervals = get_intervals(cal, now)[:MAX_INTERVALS]
    body = {"i": [[int(s.timestamp()), int(e.timestamp())] for s, e in intervals]}
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps(body, separators=(",", ":")),
    }


def fetch_calendar():
    with urllib.request.urlopen(ICS_URL, timeout=20) as r:
        return icalendar.Calendar.from_ical(r.read())


def get_intervals(cal, now):
    end = now + dt.timedelta(hours=LOOKAHEAD_HOURS)
    out = []
    for ev in recurring_ical_events.of(cal).between(now - dt.timedelta(days=1), end):
        if str(ev.get("STATUS", "")).upper() == "CANCELLED":
            continue
        if KEYWORD and KEYWORD not in str(ev.get("SUMMARY", "")).lower():
            continue
        start = ev.decoded("DTSTART")
        stop = ev.decoded("DTEND") if ev.get("DTEND") else None
        if isinstance(start, dt.datetime):
            start = aware(start)
            stop = aware(stop) if stop else start + ev.decoded("DURATION", dt.timedelta(0))
        else:  # all-day event
            if ALL_DAY_EVENTS != "include":
                continue
            stop = stop or start + ev.decoded("DURATION", dt.timedelta(days=1))
            start = dt.datetime.combine(start, dt.time(), TZ)
            stop = dt.datetime.combine(stop, dt.time(), TZ)
        if stop > now and stop > start:
            out.append((start, stop))
    return merge(out)


def aware(t):
    return t.replace(tzinfo=TZ) if t.tzinfo is None else t


def merge(intervals):
    out = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out
