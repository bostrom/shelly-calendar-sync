#!/usr/bin/env python3
"""Upload src/shelly/shelly-plug.js to the plug over its local API, with the URL from plug-url.txt filled in.

    PLUG_HOST=192.168.1.50 bin/deploy-plug.py

Creates the script if needed, turns on "Run on startup" and starts it. If the new script doesn't start,
the previous one is put back. Needs to run on the same network as the plug.

Settings, from the shell or the git-ignored .env file in the repo root, which wins:
  PLUG_HOST      the plug's address
  PLUG_PASSWORD  only if the plug's web UI has a password
  PLUG_SCRIPT    the script's name on the plug (default CalendarSync)
"""

import json
import os
import re
import shlex
import subprocess
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
CHUNK = 1024  # the plug can't take the whole script in one request


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


def load_env():
    if os.path.exists(os.path.join(ROOT, ".env")):
        for word in shlex.split(read(".env"), comments=True):
            name, sep, value = word.partition("=")
            if sep:
                os.environ[name] = value


def rpc(method, **params):
    # curl, because the plug's password check (SHA-256 digest) isn't supported by older Pythons.
    cmd = ["curl", "-sS", "-m", "15", "-d", "@-", f"http://{os.environ['PLUG_HOST']}/rpc/{method}"]
    if os.environ.get("PLUG_PASSWORD"):
        cmd += ["--digest", "-u", "admin:" + os.environ["PLUG_PASSWORD"]]
    run = subprocess.run(cmd, input=json.dumps(params), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         universal_newlines=True)
    if run.returncode:
        raise RuntimeError(f"can't reach the plug: {run.stderr.strip()}")
    try:
        result = json.loads(run.stdout) if run.stdout.strip() else {}
    except ValueError:
        raise RuntimeError(f"{method}: unexpected answer, is PLUG_PASSWORD right? {run.stdout[:100]!r}")
    if isinstance(result, dict) and "code" in result and "message" in result:
        raise RuntimeError(f"{method}: {result['message']}")
    return result or {}


def get_code(script_id):
    code = ""
    while True:
        part = rpc("Script.GetCode", id=script_id, offset=len(code), len=CHUNK)
        code += part["data"]
        if not part.get("left") or not part["data"]:
            return code


def install(script_id, code):
    """Replace the script's code and start it. Raises if it isn't running a few seconds later."""
    if rpc("Script.GetStatus", id=script_id)["running"]:
        rpc("Script.Stop", id=script_id)
    for i in range(0, len(code), CHUNK):
        rpc("Script.PutCode", id=script_id, code=code[i:i + CHUNK], append=i > 0)
    if get_code(script_id) != code:
        raise RuntimeError("the code on the plug doesn't match what was sent")
    rpc("Script.SetConfig", id=script_id, config={"enable": True})
    rpc("Script.Start", id=script_id)
    time.sleep(5)
    status = rpc("Script.GetStatus", id=script_id)
    if not status["running"] or status.get("errors"):
        raise RuntimeError(f"the script stopped: {status.get('errors')} {status.get('error_msg', '')}".strip())


def main():
    load_env()
    if not os.environ.get("PLUG_HOST"):
        sys.exit("set PLUG_HOST to the plug's address")
    name = os.environ.get("PLUG_SCRIPT", "CalendarSync")
    url = json.dumps(read("plug-url.txt").strip())
    code, count = re.subn(r"(?m)^let URL = .*$", lambda _: f"let URL = {url};", read("src", "shelly", "shelly-plug.js"))
    if count != 1 or not code.isascii():  # the plug counts bytes, so offsets would be off otherwise
        sys.exit("shelly-plug.js must have one 'let URL' line and only ASCII characters")

    scripts = [s for s in rpc("Script.List")["scripts"] if s["name"] == name]
    if scripts:
        script_id, old = scripts[0]["id"], get_code(scripts[0]["id"])
        if old == code and scripts[0]["running"] and scripts[0]["enable"]:
            print(f"{name} is already up to date")
            return
    else:
        script_id, old = rpc("Script.Create", name=name)["id"], ""

    try:
        install(script_id, code)
    except RuntimeError as e:
        print(f"failed: {e}", file=sys.stderr)
        if old:
            install(script_id, old)
            print("the previous script is back and running", file=sys.stderr)
        sys.exit(1)
    print(f"{name} updated and running")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        sys.exit(f"failed: {e}")
