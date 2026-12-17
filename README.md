# Shelly Calendar Sync

Control a Shelly Gen3 plug from a Google Calendar. It was made for a car's engine heater: put your
departures on the calendar, and the heater runs before each one for as long as the weather calls for.

```
Google Calendar ──(secret iCal URL)──┐
                                     ├──> AWS Lambda ──(JSON intervals)──> Shelly script ──> relay
Open-Meteo ──(forecast)──────────────┘
```

There are two modes:

- **Engine heater:** create an event that starts when the car should be ready to leave. The Lambda works out when
  to switch the plug on before that: earlier in colder weather, and not at all when it's mild.
  See [Engine heater mode](#engine-heater-mode).
- **Plain calendar** (default): the plug is on for exactly as long as each event lasts. No forecast is used.

How it works:

- **`src/lambda/lambda_function.py`** reads the calendar's secret iCal feed, expands recurring events, works out
  when the plug should be on and returns the next 48 hours as merged `[start, end]` pairs in Unix seconds:
  `{"i": [[1765792800, 1765803600], ...]}`.
- **`src/shelly/shelly-plug.js`** runs on the plug. It fetches that list every 5 minutes, saves it to the plug's
  KVS storage so it survives reboots and internet outages, and checks every 30 seconds whether it should be on.
  It only switches when the calendar's wanted state changes, so a manual toggle lasts until the
  next interval starts or ends. It also passes on reminders from the Lambda. It's the same script in both modes, and it doesn't use the plug's built-in Schedules.

```
bin/deploy.sh                  build the zip and create/update the Lambda
bin/deploy-plug.py             upload the script to the plug
bin/show-schedule.py           print the current schedule in plain text
src/lambda/lambda_function.py  the Lambda
src/lambda/requirements.txt    its dependencies (bundled into the zip)
src/shelly/shelly-plug.js      the script that runs on the plug
tests/                         tests for the Lambda and the plug script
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
function URL, and generates a token. If the function (`FUNCTION_NAME`, default `ShellyCalendarSync`)
already exists, it updates the code, timeout and memory and keeps any settings you don't override.
Either way, the full URL for the plug is saved to `plug-url.txt`.

Settings can also go in a `.env` file in the repo root. Both files are git-ignored.

| Variable          | Default           | Meaning                                                  |
|-------------------|-------------------|----------------------------------------------------------|
| `ICS_URL`         | (required)        | Secret iCal address                                      |
| `TOKEN`           | generated         | Shared secret the plug sends as `?token=`                |
| `KEYWORD`         | (none)            | Only events whose title contains this, case-insensitive  |
| `TZ_NAME`         | `Europe/Helsinki` | Zone for all-day and floating-time events                |
| `LOOKAHEAD_HOURS` | `48`              | How far ahead to send events                             |
| `ALL_DAY_EVENTS`  | `ignore`          | `include` to switch on for whole all-day events          |

#### Engine heater mode

Turned on by setting `LATITUDE` and `LONGITUDE`, for example in `.env`:

```sh
ICS_URL='https://calendar.google.com/calendar/ical/.../basic.ics'
LATITUDE=60.17
LONGITUDE=24.94
LEAVE_BEFORE_MIN=10
```

| Variable                | Default             | Meaning                                 |
|-------------------------|---------------------|-----------------------------------------|
| `LATITUDE`, `LONGITUDE` | (none)              | Where the car is parked                 |
| `LEAVE_BEFORE_MIN`      | `0`                 | How long before the event the car leaves |
| `HEAT_TABLE`            | `2:30,-5:45,-10:60` | `max temperature:minutes` pairs         |

If your events start when you need to be somewhere, such as work shifts, set `LEAVE_BEFORE_MIN` to the
driving time. The heating is then done by the time you leave.

The default table means:

| Forecast at departure | Heating before departure |
|-----------------------|--------------------------|
| Above +2 °C           | None                     |
| +2 °C or colder       | 30 min                   |
| -5 °C or colder       | 45 min                   |
| -10 °C or colder      | 60 min                   |

With the settings above, an event at 07:00 and a forecast of -7 °C, the plug is on from 06:05 to 07:00:
departure is at 06:50, and heating starts 45 minutes before that.

- The plug switches off when the event starts. How long the event lasts doesn't matter.
- All-day events are ignored, whatever `ALL_DAY_EVENTS` says.
- If the forecast can't be fetched, the last one is reused if there is one. Otherwise it heats for the longest
  time in the table.
- Start times can shift a little as the forecast is updated.
- Set the plug's own auto-off timer too, for example to 60 minutes. It stops the heater even if the script
  doesn't, such as when the car stays plugged in on a sick day.

#### Missing event reminder

Optional: get a push notification in the evening if the next day is a workday with no event. Install the
[ntfy](https://ntfy.sh/) app on the phone, make up a long random topic name, subscribe to it in the app, add it
to `.env` and run `bin/deploy.sh`:

```sh
NTFY_TOPIC=heater-some-long-random-string
```

| Variable           | Default           | Meaning                                                       |
|--------------------|-------------------|---------------------------------------------------------------|
| `NTFY_TOPIC`       | (none)            | Topic to notify. Anyone who knows it can read the messages    |
| `CHECK_TIME`       | `19:00`           | When to start reminding, in `TZ_NAME`                         |
| `NTFY_SCHEDULE`    | `off`             | `on` to also get the next day's schedule, see below           |
| `NTFY_LANGUAGE`    | `en`              | Language of the messages: `en`, `fi` or `sv`                  |
| `HOLIDAYS_COUNTRY` | `FI`              | Country whose public holidays are skipped                     |
| `NTFY_URL`         | `https://ntfy.sh` | Change it if you run your own ntfy server                     |

- Monday to Friday count as workdays, except public holidays. Monday is checked on Sunday evening.
- For other days off, add an all-day event, which can span several days. It doesn't need to contain `KEYWORD`.
- Several phones can subscribe to the same topic, and all of them get the messages.
- You're also notified if the calendar can't be read for several minutes in the evening.

With `NTFY_SCHEDULE=on` you also get the next day's schedule at `CHECK_TIME`, to catch events with the wrong time:

```
Friday 18 December:
07:45: heating 07:10–07:45, +0.3 °C
```

- It's sent whenever the next day has events, weekends included. Days off without events stay quiet.
- It shows the plan as it is when it's sent. The heating can still change with the forecast, and later changes to
  the calendar aren't sent again. If you add an event after a missing event reminder, though, you get the schedule.

Once `src/shelly/shelly-plug.js` is running on the plug, send a test message, which arrives within 5 minutes:

```sh
NTFY_TEST=$(date +%s) bin/deploy.sh
```

The Lambda decides when a reminder is due, but the plug sends it, so there's no reminder while the plug is offline.
ntfy limits push notifications per IP address, and since Lambda shares its addresses with other AWS users, messages
sent from there tend to be stored without popping up on the phone.

#### Check it

```sh
bin/show-schedule.py
```

```
Thu 2026-12-17 09:00  skipped, forecast +3.3 °C
Fri 2026-12-18 07:45  on 07:10 to 07:45 (35 min), forecast +0.3 °C
```

This is the current plan for each event within `LOOKAHEAD_HOURS`. For the raw response that the plug gets, use
`curl "$(cat plug-url.txt)"`.

To see why the plug was or wasn't told to switch on earlier, look at the Lambda's log:

```sh
aws logs tail /aws/lambda/ShellyCalendarSync --region eu-north-1 --since 2d --format short --filter-pattern '"event 2"'
```

```
event 2026-12-17 09:00, leave 08:55, forecast +3.3 °C -> skipped
event 2026-12-18 07:45, leave 07:40, forecast +1.2 °C -> on 07:10 to 07:45
```

There's a line when an event is first seen, when its decision changes and when it's removed, and again whenever
AWS restarts the Lambda. It shows what the plug was told, not whether it was online to switch.

### 3. Plug

On the same network as the plug, with the plug's address from the Shelly app:

```sh
PLUG_HOST=192.168.1.50 bin/deploy-plug.py
```

This uploads `src/shelly/shelly-plug.js` with the URL from `plug-url.txt` filled in, turns on "Run on startup" and
starts it. If the new script doesn't start, the previous one is put back. Run it again after changing the script.

| Variable        | Default        | Meaning                                      |
|-----------------|----------------|----------------------------------------------|
| `PLUG_HOST`     | (required)     | The plug's address                           |
| `PLUG_PASSWORD` | (none)         | Only if the plug's web UI has a password     |
| `PLUG_SCRIPT`   | `CalendarSync` | The script's name on the plug                |

These can go in `.env` too. Restarting the script applies the calendar's current state, so avoid doing it while
the heater should be running: it would start the auto-off timer again.

To do it by hand instead, go to the plug's web UI > **Scripts** > **Create script**, paste the script, set `URL` to
the one in `plug-url.txt`, **Save**, **Start**, and enable **Run on startup**. The console there shows what it does.

## Notes

- The URL contains the token, so treat it like a password. Anyone with it can read when your plug is on.
- The plug fetches every 5 minutes, and Google can take a while to update the iCal feed. Save changes at least
  10 minutes before the plug should switch on, or they may be missed.
- KVS holds about 250 bytes, so only the first ~15 intervals are kept across a reboot. That's plenty
  for bridging an outage.
- After a reboot, the plug applies the calendar's current state even if you had toggled it by hand or the
  auto-off timer had switched it off.

- Weather data by [Open-Meteo.com](https://open-meteo.com/) (CC BY 4.0), free for non-commercial use.

## Tests

```sh
python3 -m pip install -r src/lambda/requirements.txt
python3 -m unittest discover -s tests -v
```

The plug script is tested on a simulated plug. That needs [Node.js](https://nodejs.org/), except on macOS, and is
skipped if there is no JavaScript engine.
