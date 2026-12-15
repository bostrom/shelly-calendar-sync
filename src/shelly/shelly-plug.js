// Shelly Plug S Gen3 script: follow a calendar served by the AWS Lambda.
// Upload it with bin/deploy-plug.py, which fills in URL. Or paste it into the plug's web UI >
// Scripts > Create script, set URL, Save, Start, and turn on "Run on startup".
//
// - Fetches the interval list every FETCH_MIN minutes and keeps the last good copy,
//   so it keeps switching on time through short internet outages.
// - Saves that copy to KVS, so it also survives a reboot while the internet is down.
// - Retries a failed fetch after RETRY_SEC instead of waiting a full FETCH_MIN.
// - Checks every 30 s whether "now" is inside an event.
// - Only switches when the calendar's wanted state changes, so a manual toggle
//   in the app or on the button stays until the next event starts or ends.
//   After a reboot the first check always applies the calendar's state.
// - Passes on reminders from the Lambda to ntfy, once each.

let URL = "https://YOUR-FUNCTION-URL.lambda-url.eu-north-1.on.aws/?token=YOUR_TOKEN";
let SWITCH_ID = 0;
let FETCH_MIN = 5;
let RETRY_SEC = 60;
let KVS_KEY = "calsync";
let KVS_NOTIFIED = "calsync-notified";
let KVS_MAX = 250;      // KVS values are limited to ~253 bytes

let intervals = null;   // [[start, end], ...] unix seconds
let lastWant = null;
let saved = "";         // last string written to KVS, to avoid needless flash writes
let retryTimer = null;
let notified = "";      // id of the last reminder sent
let notifying = false;

function nowUnix() {
  let sys = Shelly.getComponentStatus("sys");
  return sys ? sys.unixtime : null;   // null until the plug has synced its clock
}

function isIntervalList(v) {
  if (!v || typeof v !== "object" || v.length === undefined) return false;
  for (let k = 0; k < v.length; k++) {
    let p = v[k];
    if (!p || p.length !== 2 || typeof p[0] !== "number" || typeof p[1] !== "number") return false;
  }
  return true;
}

// Compact form for KVS: "base,s1,e1,s2,e2,..." with offsets in seconds from base,
// truncated to as many whole intervals as fit in KVS_MAX characters.
function encode(list) {
  if (list.length === 0) return "0";
  let base = list[0][0];
  let s = "" + base;
  for (let k = 0; k < list.length; k++) {
    let part = "," + (list[k][0] - base) + "," + (list[k][1] - base);
    if (s.length + part.length > KVS_MAX) break;
    s += part;
  }
  return s;
}

function decode(s) {
  let n = s.split(",");
  let base = JSON.parse(n[0]);
  let out = [];
  for (let k = 1; k + 1 < n.length; k += 2) {
    out.push([base + JSON.parse(n[k]), base + JSON.parse(n[k + 1])]);
  }
  return out;
}

function save() {
  let s = encode(intervals);
  if (s === saved) return;
  Shelly.call("KVS.Set", { key: KVS_KEY, value: s }, function (res, err, msg) {
    if (err === 0) saved = s;
    else print("KVS save failed:", err, msg);
  });
}

// Restores what was saved before a reboot, then calls done whether or not there was anything.
function load(done) {
  Shelly.call("KVS.Get", { key: KVS_KEY }, function (res, err) {
    if (err === 0 && res && typeof res.value === "string") {
      try {
        intervals = decode(res.value);
        saved = res.value;
        print("loaded", intervals.length, "intervals from KVS");
        check();
      } catch (e) {
        print("KVS data unreadable");
      }
    }
    Shelly.call("KVS.Get", { key: KVS_NOTIFIED }, function (res, err) {
      if (err === 0 && res && typeof res.value === "string") notified = res.value;
      done();
    });
  });
}

// n: { id, url, body } from the Lambda. A failed attempt is repeated after the next fetch.
function notify(n) {
  if (!n || typeof n.id !== "string" || n.id === notified || notifying) return;
  notifying = true;
  let req = { url: n.url, body: n.body, content_type: "application/json", timeout: 15 };
  Shelly.call("HTTP.POST", req, function (res, err, msg) {
    notifying = false;
    if (err !== 0 || !res || res.code !== 200) {
      print("reminder failed:", err, msg, res ? res.code : "");
      return;
    }
    notified = n.id;
    Shelly.call("KVS.Set", { key: KVS_NOTIFIED, value: n.id });
    print("reminder sent:", n.id);
  });
}

function scheduleRetry() {
  if (retryTimer !== null) return;
  retryTimer = Timer.set(RETRY_SEC * 1000, false, function () {
    retryTimer = null;
    fetchCalendar();
  });
}

function fetchCalendar() {
  Shelly.call("HTTP.GET", { url: URL, timeout: 15 }, function (res, err, msg) {
    let data = null;
    if (err === 0 && res) {
      try {
        data = JSON.parse(res.body);
      } catch (e) {}
    }
    if (err !== 0 || !res || res.code !== 200) {
      print("fetch failed:", err, msg, res ? res.code : "");
      scheduleRetry();
    } else if (!data || !isIntervalList(data.i)) {
      print("bad response");
      scheduleRetry();
    } else {
      intervals = data.i;
      save();
      check();
    }
    if (data) notify(data.n);
  });
}

function check() {
  let now = nowUnix();
  if (now === null || intervals === null) return;
  let want = false;
  for (let k = 0; k < intervals.length; k++) {
    if (now >= intervals[k][0] && now < intervals[k][1]) { want = true; break; }
  }
  if (want !== lastWant) {
    Shelly.call("Switch.Set", { id: SWITCH_ID, on: want });
    print("calendar says", want ? "ON" : "OFF");
    lastWant = want;
  }
}

Timer.set(FETCH_MIN * 60 * 1000, true, fetchCalendar);
Timer.set(30 * 1000, true, check);
load(fetchCalendar);
