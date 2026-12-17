#!/usr/bin/env python3
"""Print the Lambda's current plan for each event, in plain text with times in this computer's time zone.

    bin/show-schedule.py

Uses the URL in plug-url.txt. Only reads, so a message shown here is still sent by the plug.
"""

import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def fetch(url):
    """(status, body)"""
    try:
        with urllib.request.urlopen(url, timeout=40) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:  # the body says why, and can hold a message too
        return e.code, e.read().decode(errors="replace")


def local(t):
    return dt.datetime.fromtimestamp(t).astimezone()


def describe_event(event, now):
    start = local(event["event"])

    def clock(t):
        return f"{t:%H:%M}" if t.date() == start.date() else f"{t:%a %Y-%m-%d %H:%M}"

    if "on" in event:
        on, off = local(event["on"]), local(event["off"])
        current = ", now" if on <= now < off else ""
        what = f"on {clock(on)} to {clock(off)} ({(event['off'] - event['on']) // 60} min{current})"
    else:
        what = "skipped"
    if "temp" in event:
        what += ", no forecast" if event["temp"] is None else f", forecast {event['temp']:+.1f} °C"
    return f"{start:%a %Y-%m-%d %H:%M}  {what}"


def describe(data, now):
    lines = []
    if "error" in data:
        lines.append(f"Error: {data['error']} (the plug keeps its last schedule)")
    elif not data["events"]:
        lines.append("No upcoming events")
    for event in data.get("events", []):
        lines.append(describe_event(event, now))
    if data.get("n"):
        message = json.loads(data["n"]["body"])  # its topic is left out, since it works like a password
        lines += ["", f"Message for the plug to send, once ({data['n']['id']}):", f"  {message['title']}"]
        lines += [f"  {line}" for line in message["message"].splitlines()]
    return "\n".join(lines)


def main():
    try:
        with open(os.path.join(ROOT, "plug-url.txt"), encoding="utf-8") as f:
            url = f.read().strip()
    except FileNotFoundError:
        sys.exit("plug-url.txt is missing, run bin/deploy.sh first")
    try:
        status, body = fetch(url + "&details=1")
    except OSError as e:
        sys.exit(f"can't reach the Lambda: {e}")
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if not isinstance(data, dict) or not ("events" in data or "error" in data):
        if isinstance(data, dict) and "i" in data:
            sys.exit("the Lambda is an older version, run bin/deploy.sh")
        sys.exit(f"unexpected response: HTTP {status} {body[:200]}")
    print(describe(data, dt.datetime.now().astimezone()))
    if status != 200:
        sys.exit(1)


if __name__ == "__main__":
    main()
