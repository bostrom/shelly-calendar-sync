#!/usr/bin/env python3
"""Print what the Lambda currently tells the plug, in plain text with times in this computer's time zone.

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


def describe(data, now):
    lines = []
    if "error" in data:
        lines.append(f"Error: {data['error']} (the plug keeps its last schedule)")
    if "i" in data:
        lines.append("Plug on:" if data["i"] else "Plug on: nothing planned")
    for start, end in data.get("i", []):
        s, e = (dt.datetime.fromtimestamp(t).astimezone() for t in (start, end))
        until = f"{e:%H:%M}" if s.date() == e.date() else f"{e:%a %Y-%m-%d %H:%M}"
        current = ", now" if s <= now < e else ""
        lines.append(f"  {s:%a %Y-%m-%d %H:%M} to {until} ({(end - start) // 60} min{current})")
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
        status, body = fetch(url)
    except OSError as e:
        sys.exit(f"can't reach the Lambda: {e}")
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if not isinstance(data, dict) or not ("i" in data or "error" in data):
        sys.exit(f"unexpected response: HTTP {status} {body[:200]}")
    print(describe(data, dt.datetime.now().astimezone()))
    if status != 200:
        sys.exit(1)


if __name__ == "__main__":
    main()
