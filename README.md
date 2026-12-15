# Shelly Calendar Sync

Switch a Shelly Plug S Gen3 on and off from a Google Calendar. An event on the calendar means "on".

```
Google Calendar ──(secret iCal URL)──> AWS Lambda ──(JSON intervals)──> Shelly script ──> relay
```

- **`src/lambda/lambda_function.py`** reads the calendar's secret iCal feed, expands recurring events and returns
  the next 48 hours as merged `[start, end]` pairs in Unix seconds: `{"i": [[1765792800, 1765803600], ...]}`.
- **`src/shelly/shelly-plug.js`** runs on the plug. It fetches that list every 5 minutes, saves it to the plug's
  KVS storage so it survives reboots and internet outages, and checks every 30 seconds whether an event is running.
  It only switches when the calendar's wanted state changes, so a manual toggle lasts until the next
  event starts or ends.

```
bin/deploy.sh                  build the zip and create/update the Lambda
src/lambda/lambda_function.py  the Lambda
src/lambda/requirements.txt    its dependencies (bundled into the zip)
src/shelly/shelly-plug.js      the script that runs on the plug
tests/                         unit tests for the Lambda
```

## Setup

### 1. Calendar

Google Calendar > Settings > *your calendar* > **Secret address in iCal format**. Copy the URL.
Using a dedicated calendar for the plug is simplest; otherwise set `KEYWORD` to filter events by title.

### 2. Lambda

Needs Python 3 and a configured [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html).

```sh
ICS_URL='https://calendar.google.com/calendar/ical/.../basic.ics' bin/deploy.sh
```

The first run creates an IAM role, the function (Python 3.13, 25 s timeout, 256 MB) and a public
function URL, generates a token and prints the full URL for the plug. Later runs (`bin/deploy.sh`)
only update the code, plus any environment variables you set on the command line.

| Variable          | Default           | Meaning                                                  |
|-------------------|-------------------|----------------------------------------------------------|
| `ICS_URL`         | (required)        | Secret iCal address                                      |
| `TOKEN`           | generated         | Shared secret the plug sends as `?token=`                |
| `KEYWORD`         | (none)            | Only events whose title contains this, case-insensitive  |
| `TZ_NAME`         | `Europe/Helsinki` | Zone for all-day and floating-time events                |
| `LOOKAHEAD_HOURS` | `48`              | How far ahead to send events                             |
| `ALL_DAY_EVENTS`  | `ignore`          | `include` to switch on for whole all-day events          |

Check it: `curl 'https://...lambda-url.eu-north-1.on.aws/?token=...'`

### 3. Plug

Plug web UI > **Scripts** > **Create script**, paste `src/shelly/shelly-plug.js`, set `URL` to the one printed by
`bin/deploy.sh`, **Save**, **Start**, and enable **Run on startup**. The script's console shows what it does.

## Notes

- The URL contains the token, so treat it like a password. Anyone with it can read when your plug is on.
- Changes in Google Calendar can take a while to show up in the iCal feed, and the plug fetches every
  5 minutes, so expect some delay after editing an event.
- KVS holds about 250 bytes, so only the first ~15 intervals are kept across a reboot. That's plenty
  for bridging an outage.
- After a reboot, the plug applies the calendar's current state even if you had toggled it by hand.

## Tests

```sh
python3 -m pip install -r src/lambda/requirements.txt
python3 -m unittest discover -s tests -v
```
