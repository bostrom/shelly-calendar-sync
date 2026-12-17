"""Run from the repo root: python3 -m unittest discover -s tests -v
(needs icalendar and recurring-ical-events installed)"""

import datetime as dt
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "lambda"))
os.environ.setdefault("TOKEN", "secret")
os.environ.setdefault("TZ_NAME", "Europe/Helsinki")

import icalendar  # noqa: E402

import lambda_function as lf  # noqa: E402

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 15, 10, 0, tzinfo=UTC)

ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:past
DTSTART:20261215T060000Z
DTEND:20261215T070000Z
SUMMARY:Already over
END:VEVENT
BEGIN:VEVENT
UID:running
DTSTART:20261215T090000Z
DTEND:20261215T110000Z
SUMMARY:Heater running
END:VEVENT
BEGIN:VEVENT
UID:overlap
DTSTART:20261215T103000Z
DTEND:20261215T120000Z
SUMMARY:Heater overlap
END:VEVENT
BEGIN:VEVENT
UID:cancelled
DTSTART:20261215T140000Z
DTEND:20261215T150000Z
STATUS:CANCELLED
SUMMARY:Heater cancelled
END:VEVENT
BEGIN:VEVENT
UID:floating
DTSTART:20261216T080000
DURATION:PT30M
SUMMARY:Floating local time
END:VEVENT
BEGIN:VEVENT
UID:daily
DTSTART:20261215T200000Z
DTEND:20261215T210000Z
RRULE:FREQ=DAILY;COUNT=5
SUMMARY:Heater daily
END:VEVENT
BEGIN:VEVENT
UID:allday
DTSTART;VALUE=DATE:20261216
DTEND;VALUE=DATE:20261217
SUMMARY:All day
END:VEVENT
END:VCALENDAR
"""


def ts(*args, tz=UTC):
    return int(dt.datetime(*args, tzinfo=tz).timestamp())


def intervals(**env):
    cal = icalendar.Calendar.from_ical(ICS)
    with mock.patch.multiple(lf, **{"KEYWORD": "", "ALL_DAY_EVENTS": "ignore", **env}):
        return [[int(s.timestamp()), int(e.timestamp())] for s, e in lf.get_intervals(cal, NOW)]


class GetIntervals(unittest.TestCase):
    def test_default(self):
        hel = lf.TZ
        self.assertEqual(intervals(), [
            [ts(2026, 12, 15, 9), ts(2026, 12, 15, 12)],         # running + overlap merged
            [ts(2026, 12, 15, 20), ts(2026, 12, 15, 21)],
            [ts(2026, 12, 16, 8, tz=hel), ts(2026, 12, 16, 8, 30, tz=hel)],  # floating = Helsinki
            [ts(2026, 12, 16, 20), ts(2026, 12, 16, 21)],
        ])

    def test_keyword(self):
        self.assertEqual(intervals(KEYWORD="heater"), [
            [ts(2026, 12, 15, 9), ts(2026, 12, 15, 12)],
            [ts(2026, 12, 15, 20), ts(2026, 12, 15, 21)],
            [ts(2026, 12, 16, 20), ts(2026, 12, 16, 21)],
        ])

    def test_all_day_included(self):
        hel = lf.TZ
        got = intervals(ALL_DAY_EVENTS="include", KEYWORD="all day")
        self.assertEqual(got, [[ts(2026, 12, 16, tz=hel), ts(2026, 12, 17, tz=hel)]])

    def test_merge_touching(self):
        a = dt.datetime(2026, 1, 1, 1, tzinfo=UTC)
        b = dt.datetime(2026, 1, 1, 2, tzinfo=UTC)
        c = dt.datetime(2026, 1, 1, 3, tzinfo=UTC)
        self.assertEqual(lf.merge([(b, c), (a, b)]), [(a, c)])


class HeaterMode(unittest.TestCase):
    def test_table(self):
        for temp, minutes in [(2.1, 0), (2, 30), (-4.9, 30), (-5, 45), (-9.9, 45), (-10, 60), (-30, 60), (None, 60)]:
            self.assertEqual(lf.heating_time(temp), dt.timedelta(minutes=minutes), temp)

    def heater(self, temp, **env):
        forecast = {h: temp for h in range(ts(2026, 12, 15), ts(2026, 12, 19), 3600)}
        with mock.patch.object(lf, "get_forecast", return_value=forecast):
            return intervals(LATITUDE="60", LONGITUDE="25", KEYWORD="daily", **env)

    def test_heats_before_event(self):
        self.assertEqual(self.heater(-7), [
            [ts(2026, 12, 15, 19, 15), ts(2026, 12, 15, 20)],
            [ts(2026, 12, 16, 19, 15), ts(2026, 12, 16, 20)],
        ])

    def test_leave_before(self):
        got = self.heater(-20, LEAVE_BEFORE=dt.timedelta(minutes=20))
        self.assertEqual(got[0], [ts(2026, 12, 15, 18, 40), ts(2026, 12, 15, 20)])

    def test_mild_weather(self):
        self.assertEqual(self.heater(5, LEAVE_BEFORE=dt.timedelta(minutes=20)), [])

    def test_forecast_failure(self):
        with mock.patch.multiple(lf, _forecast={}, _forecast_time=0), \
                mock.patch.object(lf.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertEqual(lf.get_forecast(), {})


class PlanLog(unittest.TestCase):
    EVENT = "BEGIN:VEVENT\nUID:a\nDTSTART:20261216T054500Z\nDTEND:20261216T140000Z\nSUMMARY:Secret\nEND:VEVENT\n"

    def setUp(self):
        patcher = mock.patch.multiple(lf, _logged={}, KEYWORD="", LATITUDE="60", LONGITUDE="25",
                                      LEAVE_BEFORE=dt.timedelta(minutes=5))
        patcher.start()
        self.addCleanup(patcher.stop)

    def log(self, temp, events=EVENT, now=NOW):
        cal = icalendar.Calendar.from_ical(f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:x\n{events}END:VCALENDAR\n")
        forecast = {} if temp is None else {ts(2026, 12, 16, 6): temp}
        with mock.patch.object(lf, "get_forecast", return_value=forecast), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            lf.get_intervals(cal, now)
        return out.getvalue().splitlines()

    def test_logs_changed_decisions(self):
        event = "event 2026-12-16 07:45, leave 07:40, "
        self.assertEqual(self.log(3.3), [event + "forecast +3.3 °C -> skipped"])
        self.assertEqual(self.log(2.5), [])  # still skipped
        self.assertEqual(self.log(1.2), [event + "forecast +1.2 °C -> on 07:10 to 07:45"])
        self.assertEqual(self.log(None), [event + "no forecast -> on 06:40 to 07:45"])

    def test_removed(self):
        self.log(3.3)
        self.assertEqual(self.log(3.3, events=""), ["event 2026-12-16 07:45 -> removed"])
        self.assertEqual(self.log(3.3, events=""), [])

    def test_over_is_not_removed(self):
        self.log(1.2)
        self.assertEqual(self.log(1.2, now=dt.datetime(2026, 12, 16, 5, 45, tzinfo=UTC)), [])

    def test_plain_calendar(self):
        with mock.patch.multiple(lf, LATITUDE="", LONGITUDE=""):
            self.assertEqual(self.log(None), ["event 2026-12-16 07:45 -> on 07:45 to 16:00"])

    def test_other_day(self):
        early = self.EVENT.replace("20261216T054500Z", "20261215T223000Z")  # 00:30 in Helsinki
        self.assertEqual(self.log(None, early), ["event 2026-12-16 00:30, leave 00:25, no forecast "
                                                 "-> on 2026-12-15 23:25 to 00:30"])


class Reminder(unittest.TestCase):
    def check(self, today, *events, hour=20, **env):
        """The kind of reminder sent on the evening of today, or None."""
        body = "".join(f"BEGIN:VEVENT\nUID:{i}\n{e}\nEND:VEVENT\n" for i, e in enumerate(events))
        cal = icalendar.Calendar.from_ical(f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:x\n{body}END:VCALENDAR\n")
        now = dt.datetime(*today, hour, tzinfo=lf.TZ)
        with mock.patch.multiple(lf, **{"KEYWORD": "", "NTFY_TOPIC": "topic", **env}):
            got = lf.with_reminder({}, cal, now.astimezone(UTC)).get("n")
        return got and got["id"].split("-")[0]

    def test_missing(self):
        self.assertEqual(self.check((2026, 12, 15)), "missing")
        self.assertEqual(self.check((2026, 12, 13)), "missing")  # Sunday, for Monday

    def test_event(self):
        ev = "DTSTART:20261216T054500Z\nDTEND:20261216T140000Z\nSUMMARY:Work"
        self.assertEqual(self.check((2026, 12, 15), ev), None)
        self.assertEqual(self.check((2026, 12, 14), ev), "missing")
        self.assertEqual(self.check((2026, 12, 16), ev), "missing")
        self.assertEqual(self.check((2026, 12, 15), ev, KEYWORD="heater"), "missing")
        self.assertEqual(self.check((2026, 12, 15), ev + "\nSTATUS:CANCELLED"), "missing")

    def test_local_midnight(self):
        late = "DTSTART:20261216T223000Z\nDTEND:20261216T230000Z"  # 00:30 on the 17th in Helsinki
        self.assertEqual(self.check((2026, 12, 15), late), "missing")
        self.assertEqual(self.check((2026, 12, 16), late), None)

    def test_all_day_means_day_off(self):
        off = "DTSTART;VALUE=DATE:20261215\nDTEND;VALUE=DATE:20261217\nSUMMARY:Loma"  # 15th and 16th
        self.assertEqual(self.check((2026, 12, 13), off), "missing")
        self.assertEqual(self.check((2026, 12, 14), off, KEYWORD="heater"), None)
        self.assertEqual(self.check((2026, 12, 15), off), None)
        self.assertEqual(self.check((2026, 12, 16), off), "missing")

    def test_days_off(self):
        self.assertEqual(self.check((2026, 12, 18)), None)  # Saturday
        self.assertEqual(self.check((2026, 12, 23)), None)  # Christmas Eve
        self.assertEqual(self.check((2027, 1, 5)), None)    # Epiphany

    def test_time_of_day(self):
        self.assertIsNone(self.check((2026, 12, 15), hour=18))
        self.assertEqual(self.check((2026, 12, 15), hour=19), "missing")
        self.assertIsNone(self.check((2026, 12, 15), NTFY_TOPIC=""))

    def test_messages(self):
        for language, expected in (
            ("en", "Wednesday 16 December has no event"),
            ("fi", "Keskiviikolle 16. joulukuuta ei ole tapahtumaa"),
            ("sv", "Onsdag 16 december saknar händelse"),
            ("xx", "Wednesday 16 December has no event"),  # unknown: English
        ):
            with mock.patch.multiple(lf, NTFY_LANGUAGE=language, NTFY_TOPIC="topic"):
                got = {k: lf.make_reminder(k, k, dt.date(2026, 12, 16)) for k in lf.MESSAGES["en"]}
            sent = json.loads(got["missing"]["body"])
            self.assertTrue(sent["message"].startswith(expected), sent)
            self.assertTrue(got["missing"]["body"].isascii())

    def test_languages_are_complete(self):
        for language, texts in lf.MESSAGES.items():
            self.assertEqual(texts.keys(), lf.MESSAGES["en"].keys(), language)
        for language, (_, weekdays, months) in lf.DATES.items():
            self.assertEqual((len(weekdays), len(months)), (7, 12), language)

    def test_test_message(self):
        sent = int(dt.datetime(2026, 12, 15, 12, tzinfo=lf.TZ).timestamp())
        self.assertEqual(self.check((2026, 12, 15), hour=12, NTFY_TEST=sent), "test")
        self.assertIsNone(self.check((2026, 12, 15), hour=13, NTFY_TEST=sent))

    def test_unreadable_calendar(self):
        now = dt.datetime(2026, 12, 15, 20, tzinfo=lf.TZ)
        for failures, expected in ((4, None), (5, "unreadable-2026-12-15")):
            with mock.patch.multiple(lf, NTFY_TOPIC="topic", _calendar_failures=failures):
                got = lf.with_reminder({}, None, now).get("n")
            self.assertEqual(got and got["id"], expected)

    def test_errors_do_not_affect_heating(self):
        with mock.patch.multiple(lf, NTFY_TOPIC="topic", get_reminder=mock.Mock(side_effect=ValueError("bug"))):
            self.assertEqual(lf.with_reminder({"i": [[1, 2]]}, None, NOW), {"i": [[1, 2]]})


class Schedule(unittest.TestCase):
    WORK = "DTSTART:20261216T054500Z\nDTEND:20261216T140000Z\nSUMMARY:Secret"
    LATE = "DTSTART:20261216T150000Z\nDTEND:20261216T160000Z"
    OFF = "DTSTART;VALUE=DATE:20261216\nDTEND;VALUE=DATE:20261217"

    def send(self, *events, today=(2026, 12, 15), hour=20, temp=0.3, **env):
        """(id, message) sent on the evening of today, or None."""
        body = "".join(f"BEGIN:VEVENT\nUID:{i}\n{e}\nEND:VEVENT\n" for i, e in enumerate(events))
        cal = icalendar.Calendar.from_ical(f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:x\n{body}END:VCALENDAR\n")
        # 07:40 and 16:55 in Helsinki, to the nearest hour
        forecast = {} if temp is None else {ts(2026, 12, 16, 6): temp, ts(2026, 12, 16, 15): 3.3}
        settings = {"KEYWORD": "", "NTFY_TOPIC": "topic", "NTFY_SCHEDULE": True, "NTFY_LANGUAGE": "en",
                    "LATITUDE": "60", "LONGITUDE": "25", "LEAVE_BEFORE": dt.timedelta(minutes=5), **env}
        with mock.patch.multiple(lf, **settings), mock.patch.object(lf, "get_forecast", return_value=forecast):
            got = lf.get_reminder(cal, dt.datetime(*today, hour, tzinfo=lf.TZ))
        return got and (got["id"], json.loads(got["body"])["message"])

    def test_schedule(self):
        self.assertEqual(self.send(self.LATE, self.WORK), (
            "schedule-2026-12-16",
            "Wednesday 16 December:\n07:45: heating 07:10–07:45, +0.3 °C\n17:00: no heating, +3.3 °C"))

    def test_languages(self):
        self.assertEqual(self.send(self.WORK, NTFY_LANGUAGE="sv")[1],
                         "Onsdag 16 december:\n07:45: värmer 07:10–07:45, +0,3 °C")
        self.assertEqual(self.send(self.WORK, NTFY_LANGUAGE="fi", temp=None)[1],
                         "Keskiviikolle 16. joulukuuta:\n07:45: lämmitys 06:40–07:45, ei ennustetta")
        self.assertEqual(lf.SCHEDULE_WORDS.keys(), lf.MESSAGES.keys())

    def test_plain_calendar(self):
        self.assertEqual(self.send(self.WORK, LATITUDE="", LONGITUDE="")[1],
                         "Wednesday 16 December:\non 07:45–16:00")

    def test_when(self):
        self.assertIsNone(self.send(self.WORK, NTFY_SCHEDULE=False))
        self.assertIsNone(self.send(self.WORK, hour=18))
        self.assertEqual(self.send()[0], "missing-2026-12-16")
        self.assertEqual(self.send(self.WORK, KEYWORD="heater")[0], "missing-2026-12-16")
        self.assertIsNone(self.send(self.OFF))
        self.assertEqual(self.send(self.OFF, self.WORK)[0], "schedule-2026-12-16")
        self.assertIsNone(self.send(today=(2026, 12, 18)))  # nothing on Saturday
        saturday = self.WORK.replace("20261216", "20261219")
        self.assertEqual(self.send(saturday, today=(2026, 12, 18))[0], "schedule-2026-12-19")


class Handler(unittest.TestCase):
    def test_bad_token(self):
        self.assertEqual(lf.lambda_handler({"queryStringParameters": {"token": "nope"}}, None)["statusCode"], 403)
        self.assertEqual(lf.lambda_handler({}, None)["statusCode"], 403)

    def test_ok(self):
        with mock.patch.object(lf, "fetch_calendar", return_value=icalendar.Calendar.from_ical(ICS)):
            res = lf.lambda_handler({"queryStringParameters": {"token": "secret"}}, None)
        self.assertEqual(res["statusCode"], 200)
        self.assertIn("i", json.loads(res["body"]))

    def test_details(self):
        ics = ICS.replace(b"20261215T", b"20261216T")  # only the shape matters here
        cal = icalendar.Calendar.from_ical(ics)
        hour = ts(2026, 12, 16, 14)
        with mock.patch.multiple(lf, LATITUDE="60", LONGITUDE="25", KEYWORD="", LEAVE_BEFORE=dt.timedelta(0)), \
                mock.patch.object(lf, "get_forecast", return_value={ts(2026, 12, 16, 9): 0.3, ts(2026, 12, 16, 20): 5.0}):
            got = {e["event"]: e for e in lf.get_details(cal, NOW)}
        nine, eight_pm = ts(2026, 12, 16, 9), ts(2026, 12, 16, 20)
        self.assertEqual(got[nine], {"event": nine, "on": nine - 1800, "off": nine, "temp": 0.3})
        self.assertEqual(got[eight_pm], {"event": eight_pm, "temp": 5.0})
        self.assertNotIn(hour, got)  # cancelled
        with mock.patch.multiple(lf, LATITUDE="", LONGITUDE=""):
            self.assertNotIn("temp", lf.get_details(cal, NOW)[0])

    def test_details_only_on_request(self):
        for params, expected in (({}, False), ({"details": "1"}, True)):
            with mock.patch.object(lf, "fetch_calendar", return_value=icalendar.Calendar.from_ical(ICS)):
                res = lf.lambda_handler({"queryStringParameters": {"token": "secret", **params}}, None)
            self.assertEqual("events" in json.loads(res["body"]), expected)

    def test_fetch_failure(self):
        with mock.patch.object(lf, "fetch_calendar", side_effect=OSError("down")):
            res = lf.lambda_handler({"queryStringParameters": {"token": "secret"}}, None)
        self.assertEqual(res["statusCode"], 502)


if __name__ == "__main__":
    unittest.main()
