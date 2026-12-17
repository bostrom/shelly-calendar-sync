"""
AWS Lambda: Google Calendar (secret iCal URL) -> compact on/off intervals for a Shelly script.

Returns JSON like {"i": [[start_unix, end_unix], ...]} for the next LOOKAHEAD_HOURS,
with overlapping events merged. Times are unix seconds, so time zones don't matter on the plug.
With &details=1 in the URL, "events" is added with what was decided for each event, for bin/show-schedule.py.

Environment variables:
  ICS_URL          Google Calendar > Settings > (calendar) > "Secret address in iCal format"
  TOKEN            any long random string; the plug sends it as ?token=...
  KEYWORD          optional; only events whose title contains this (case-insensitive)
  TZ_NAME          zone for all-day / floating events (default Europe/Helsinki)
  LOOKAHEAD_HOURS  default 48
  ALL_DAY_EVENTS   "ignore" (default) or "include"

Engine heater mode, on when LATITUDE and LONGITUDE are set: an event starts when the car should be
ready to leave, and the plug is switched on ahead of it, depending on the forecast (Open-Meteo, no API key):
  LATITUDE, LONGITUDE  where the car is parked
  LEAVE_BEFORE_MIN     how long before the event the car leaves, if events mark arrival (default 0)
  HEAT_TABLE           "max temperature:minutes" pairs (default "2:30,-5:45,-10:60");
                       warmer than the highest temperature means no heating

Missing event reminder, on when NTFY_TOPIC is set. It is added to the response as
"n": {"id": ..., "url": ..., "body": ...}, and the plug posts body to url once per id. The plug sends it because
ntfy limits push notifications per IP address, and Lambda shares its addresses with other AWS users.
  CHECK_TIME       remind from this time in the evening (default 19:00)
  NTFY_SCHEDULE    "on" to also send tomorrow's schedule when there are events (default off)
  NTFY_TEST        unix time; sends a test message if it's less than 30 minutes ago
  NTFY_TOPIC       ntfy topic to notify; anyone who knows the name can read it, so make it long and random
  NTFY_URL         default https://ntfy.sh
  NTFY_LANGUAGE    "en" (default), "fi" or "sv"
  HOLIDAYS_COUNTRY public holidays to skip (default FI)

Runtime: Python 3.12/3.13. Dependencies (pure Python) go in the zip, see bin/deploy.sh.
"""

import datetime as dt
import hmac
import json
import os
import time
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

LATITUDE = os.environ.get("LATITUDE", "")
LONGITUDE = os.environ.get("LONGITUDE", "")
LEAVE_BEFORE = dt.timedelta(minutes=int(os.environ.get("LEAVE_BEFORE_MIN", "0")))
HEAT_TABLE = sorted(  # coldest first
    (float(t), int(m))
    for t, m in (pair.split(":") for pair in os.environ.get("HEAT_TABLE", "2:30,-5:45,-10:60").split(","))
)
FORECAST_MAX_AGE = 30 * 60  # seconds

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
NTFY_URL = os.environ.get("NTFY_URL", "https://ntfy.sh")
CHECK_TIME = dt.time(*map(int, os.environ.get("CHECK_TIME", "19:00").split(":")))
NTFY_TEST = int(os.environ.get("NTFY_TEST") or 0)
NTFY_LANGUAGE = os.environ.get("NTFY_LANGUAGE", "en")
NTFY_SCHEDULE = os.environ.get("NTFY_SCHEDULE", "off").lower() == "on"
HOLIDAYS_COUNTRY = os.environ.get("HOLIDAYS_COUNTRY", "FI")

MESSAGES = {  # title, text
    "en": {
        "missing": ("No event for tomorrow", "{day} has no event in the calendar, so the heater won't start. "
                    "Add an event, or an all-day event if it's a day off."),
        "unreadable": ("Calendar problem", "The heater calendar can't be read, so new events may not reach the plug."),
        "schedule": ("Tomorrow's heating", "{day}:\n{lines}"),
        "test": ("Test", "Reminders about missing heater events will show up here."),
    },
    "fi": {
        "missing": ("Huomenna ei ole tapahtumaa", "{day} ei ole tapahtumaa kalenterissa, joten moottorinlämmitin "
                    "ei käynnisty. Lisää tapahtuma, tai koko päivän tapahtuma, jos kyseessä on vapaapäivä."),
        "unreadable": ("Ongelma kalenterissa", "Lämmittimen kalenteria ei voi lukea, "
                       "joten uudet tapahtumat eivät ehkä välity lämmittimelle."),
        "schedule": ("Huomisen lämmitys", "{day}:\n{lines}"),
        "test": ("Testi", "Saat tänne muistutuksen, kun lämmittimen kalenterista puuttuu tapahtuma."),
    },
    "sv": {
        "missing": ("Ingen händelse i morgon", "{day} saknar händelse i kalendern, så motorvärmaren startar inte. "
                    "Lägg till en händelse, eller en heldagshändelse om det är en ledig dag."),
        "unreadable": ("Problem med kalendern", "Det går inte att läsa motorvärmarens kalender, "
                       "så nya händelser kanske inte når värmaren."),
        "schedule": ("Morgondagens uppvärmning", "{day}:\n{lines}"),
        "test": ("Test", "Här får du påminnelser när motorvärmaren saknar händelser i kalendern."),
    },
}
# Words for the lines of the "schedule" text: heating, no heating, no forecast, on (plain calendar)
SCHEDULE_WORDS = {
    "en": ("heating", "no heating", "no forecast", "on"),
    "fi": ("lämmitys", "ei lämmitystä", "ei ennustetta", "päällä"),
    "sv": ("värmer", "ingen uppvärmning", "ingen prognos", "på"),
}
# Date format, weekdays from Monday and months, inflected to fit the "missing" text. English uses strftime.
DATES = {
    "sv": ("{weekday} {day} {month}",
           "Måndag Tisdag Onsdag Torsdag Fredag Lördag Söndag".split(),
           "januari februari mars april maj juni juli augusti september oktober november december".split()),
    "fi": ("{weekday} {day}. {month}",
           "Maanantaille Tiistaille Keskiviikolle Torstaille Perjantaille Lauantaille Sunnuntaille".split(),
           "tammikuuta helmikuuta maaliskuuta huhtikuuta toukokuuta kesäkuuta heinäkuuta elokuuta "
           "syyskuuta lokakuuta marraskuuta joulukuuta".split()),
}

_forecast = {}  # unix hour -> deg C, reused while the Lambda stays warm
_forecast_time = 0
_calendar_failures = 0  # in a row, while the Lambda stays warm
_logged = {}  # (uid, event start) -> (stop, decision) last logged, while the Lambda stays warm


def lambda_handler(event, context):
    global _calendar_failures
    params = (event or {}).get("queryStringParameters") or {}
    if not TOKEN or not hmac.compare_digest(params.get("token", ""), TOKEN):
        return {"statusCode": 403, "body": "forbidden"}

    now = dt.datetime.now(dt.timezone.utc)
    try:
        cal = fetch_calendar()
        _calendar_failures = 0
    except Exception as e:  # network error, bad ICS, Google hiccup: plug keeps its last copy
        print(f"calendar fetch failed: {e!r}")
        _calendar_failures += 1
        return {"statusCode": 502, "body": dump(with_reminder({"error": "calendar unavailable"}, None, now))}

    intervals = get_intervals(cal, now)[:MAX_INTERVALS]
    body = {"i": [[int(s.timestamp()), int(e.timestamp())] for s, e in intervals]}
    if params.get("details") == "1":
        body["events"] = get_details(cal, now)
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": dump(with_reminder(body, cal, now)),
    }


def dump(body):
    return json.dumps(body, separators=(",", ":"))


def fetch_calendar():
    with urllib.request.urlopen(ICS_URL, timeout=20) as r:
        return icalendar.Calendar.from_ical(r.read())


def with_reminder(body, cal, now):
    """Add a reminder if one is due. Whatever goes wrong here must not affect the heating."""
    try:
        reminder = get_reminder(cal, now.astimezone(TZ)) if NTFY_TOPIC else None
    except Exception as e:
        print(f"reminder failed: {e!r}")
        reminder = None
    return {**body, "n": reminder} if reminder else body


def get_reminder(cal, now):
    """cal is None if it couldn't be fetched."""
    if 0 <= now.timestamp() - NTFY_TEST < 30 * 60:
        return make_reminder("test", f"test-{NTFY_TEST}")
    if now.time() < CHECK_TIME:
        return None
    tomorrow = now.date() + dt.timedelta(days=1)
    if cal is None:  # the plug retries every minute, so this is a few minutes of failures
        return make_reminder("unreadable", f"unreadable-{now.date()}") if _calendar_failures >= 5 else None
    if NTFY_SCHEDULE:
        lines = schedule_lines(cal, tomorrow)
        if lines:
            return make_reminder("schedule", f"schedule-{tomorrow}", tomorrow, "\n".join(lines))
    if is_planned(cal, tomorrow) or not is_workday(tomorrow):
        return None
    return make_reminder("missing", f"missing-{tomorrow}", tomorrow)


def schedule_lines(cal, day):
    """A line for each event that starts on the day, such as "07:45: heating 07:10-07:45, +0.3 °C"."""
    heating, no_heating, no_forecast, on = SCHEDULE_WORDS.get(NTFY_LANGUAGE, SCHEDULE_WORDS["en"])
    begin = dt.datetime.combine(day, dt.time(), TZ)
    lines = []
    for _, event_start, start, stop, temp in sorted(
            get_plan(cal, begin, begin + dt.timedelta(days=1)), key=lambda p: p[1]):
        event_start = event_start.astimezone(TZ)
        if event_start.date() != day:
            continue
        times = f"{start.astimezone(TZ):%H:%M}–{stop.astimezone(TZ):%H:%M}"
        if not is_heater_mode():
            lines.append(f"{on} {times}")
            continue
        forecast = no_forecast if temp is None else f"{temp:+.1f} °C"
        if NTFY_LANGUAGE in DATES:  # both use a decimal comma
            forecast = forecast.replace(".", ",")
        what = f"{heating} {times}" if stop > start else no_heating
        lines.append(f"{event_start:%H:%M}: {what}, {forecast}")
    return lines


def is_workday(day):
    import holidays  # large, and only needed here

    return day.weekday() < 5 and day not in holidays.country_holidays(HOLIDAYS_COUNTRY, years=day.year)


def is_planned(cal, day):
    """True if a timed event starts on the day, or any all-day event (a day off) covers it."""
    start = dt.datetime.combine(day, dt.time(), TZ)
    for ev in recurring_ical_events.of(cal).between(start, start + dt.timedelta(days=1)):
        if is_cancelled(ev):
            continue
        first = ev.decoded("DTSTART")
        if isinstance(first, dt.datetime):
            if aware(first).astimezone(TZ).date() == day and has_keyword(ev):
                return True
        else:
            last = ev.decoded("DTEND") if ev.get("DTEND") else first + dt.timedelta(days=1)
            if first <= day < last:
                return True
    return False


def format_day(day):
    if NTFY_LANGUAGE not in DATES:
        return f"{day:%A} {day.day} {day:%B}"
    pattern, weekdays, months = DATES[NTFY_LANGUAGE]
    return pattern.format(weekday=weekdays[day.weekday()], day=day.day, month=months[day.month - 1])


def make_reminder(kind, reminder_id, day=None, lines=""):
    title, message = MESSAGES.get(NTFY_LANGUAGE, MESSAGES["en"])[kind]
    message = message.format(day=format_day(day) if day else "", lines=lines)
    return {"id": reminder_id, "url": NTFY_URL, "body": dump(
        {"topic": NTFY_TOPIC, "title": title, "message": message, "tags": ["car"],
         "click": "https://calendar.google.com/"})}


def get_forecast():
    """Hourly temperatures. On failure, whatever was fetched earlier (possibly nothing)."""
    global _forecast, _forecast_time
    if time.time() - _forecast_time > FORECAST_MAX_AGE:
        url = (
            f"https://api.open-meteo.com/v1/forecast?latitude={LATITUDE}&longitude={LONGITUDE}"
            f"&hourly=temperature_2m&timeformat=unixtime&forecast_days={LOOKAHEAD_HOURS // 24 + 2}"
        )
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                hourly = json.load(r)["hourly"]
            _forecast = {t: c for t, c in zip(hourly["time"], hourly["temperature_2m"]) if c is not None}
            _forecast_time = time.time()
        except Exception as e:
            print(f"forecast fetch failed: {e!r}")
    return _forecast


def heating_time(temp):
    if temp is None:  # no forecast: better too warm than a cold engine
        return dt.timedelta(minutes=max(m for _, m in HEAT_TABLE))
    for limit, minutes in HEAT_TABLE:
        if temp <= limit:
            return dt.timedelta(minutes=minutes)
    return dt.timedelta(0)


def departure_temp(event_start, forecast):
    return forecast.get(round((event_start - LEAVE_BEFORE).timestamp() / 3600) * 3600)


def heating_interval(event_start, temp):
    """Heat up until departure, and stay on until the event starts in case of a late departure."""
    heat = heating_time(temp)
    return (event_start - LEAVE_BEFORE - heat, event_start) if heat else (event_start, event_start)


def is_heater_mode():
    return bool(LATITUDE and LONGITUDE)


def get_plan(cal, begin, end):
    """(uid, event start, start, stop, forecast) for each event in the period. start == stop means skipped."""
    heater_mode = is_heater_mode()
    forecast = get_forecast() if heater_mode else {}
    plan = []
    for ev in recurring_ical_events.of(cal).between(begin, end):
        if is_cancelled(ev) or not has_keyword(ev):
            continue
        start = ev.decoded("DTSTART")
        stop = ev.decoded("DTEND") if ev.get("DTEND") else None
        if isinstance(start, dt.datetime):
            start = aware(start)
            stop = aware(stop) if stop else start + ev.decoded("DURATION", dt.timedelta(0))
        else:  # all-day event
            if heater_mode or ALL_DAY_EVENTS != "include":
                continue
            stop = stop or start + ev.decoded("DURATION", dt.timedelta(days=1))
            start = dt.datetime.combine(start, dt.time(), TZ)
            stop = dt.datetime.combine(stop, dt.time(), TZ)
        event_start, temp = start, None
        if heater_mode:
            temp = departure_temp(event_start, forecast)
            start, stop = heating_interval(event_start, temp)
        plan.append((str(ev.get("UID")), event_start, start, stop, temp))
    return plan


def upcoming_plan(cal, now):
    plan = get_plan(cal, now - dt.timedelta(days=1), now + dt.timedelta(hours=LOOKAHEAD_HOURS))
    return [p for p in plan if p[3] > now]


def get_details(cal, now):
    """Every upcoming event, also skipped ones, which have no "on" and "off". "temp" is only there in heater mode."""
    details = []
    for _, event_start, start, stop, temp in sorted(upcoming_plan(cal, now), key=lambda p: p[1]):
        event = {"event": int(event_start.timestamp())}
        if stop > start:
            event.update(on=int(start.timestamp()), off=int(stop.timestamp()))
        if is_heater_mode():
            event["temp"] = temp
        details.append(event)
    return details


def get_intervals(cal, now):
    plan = upcoming_plan(cal, now)
    log_plan({(uid, event_start): rest for uid, event_start, *rest in plan}, now)
    return merge([(start, stop) for _, _, start, stop, _ in plan if stop > start])


def log_plan(plan, now):
    """Log what was decided for each event, when it's new or has changed. Titles are left out on purpose."""
    global _logged
    logged = {}
    for key, (start, stop, temp) in plan.items():
        event_start = key[1].astimezone(TZ)

        def clock(t):
            t = t.astimezone(TZ)
            return f"{t:%H:%M}" if t.date() == event_start.date() else f"{t:%Y-%m-%d %H:%M}"

        decision = f"on {clock(start)} to {clock(stop)}" if stop > start else "skipped"
        logged[key] = (stop, decision)
        if _logged.get(key, (None, None))[1] != decision:
            forecast = "no forecast" if temp is None else f"forecast {temp:+.1f} °C"
            why = f", leave {clock(event_start - LEAVE_BEFORE)}, {forecast}" if is_heater_mode() else ""
            print(f"event {event_start:%Y-%m-%d %H:%M}{why} -> {decision}")
    for key, (stop, _) in _logged.items():
        if key not in logged and stop > now:  # not just over: deleted, moved or cancelled
            print(f"event {key[1].astimezone(TZ):%Y-%m-%d %H:%M} -> removed")
    _logged = logged


def is_cancelled(ev):
    return str(ev.get("STATUS", "")).upper() == "CANCELLED"


def has_keyword(ev):
    return KEYWORD in str(ev.get("SUMMARY", "")).lower()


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
