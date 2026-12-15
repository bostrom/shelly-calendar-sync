// Tests for src/shelly/shelly-plug.js on a simulated plug. Run through test_shelly_plug.py,
// which puts the script's source in SOURCE and runs this file with Node.js or macOS's jsc.

const out = typeof console !== "undefined" && typeof process !== "undefined" ? console.log : print;

// A plug with the script running. Answers arrive when settle() is called, as they're asynchronous on the plug.
function Plug(options) {
  const o = options || {};
  const plug = this;
  plug.now = "now" in o ? o.now : 1000;
  plug.kvs = o.kvs || {};
  plug.reply = o.reply || null;   // { code, body }, or null when offline
  plug.postCode = 200;
  plug.posts = [];
  plug.switched = [];
  plug.log = [];
  plug.timers = [];
  plug.kvsWrites = 0;
  let queue = [];

  function answer(method, p) {
    if (method === "KVS.Get") return p.key in plug.kvs ? [{ value: plug.kvs[p.key] }, 0] : [null, -105, "not found"];
    if (method === "KVS.Set") {
      if (p.key.length > 42 || p.value.length > 253) return [null, -103, "too long"];
      plug.kvs[p.key] = p.value;
      plug.kvsWrites++;
      return [{}, 0];
    }
    if (method === "Switch.Set") { plug.switched.push(p.on); return [{}, 0]; }
    if (method === "HTTP.GET") return plug.reply ? [plug.reply, 0] : [null, -104, "timeout"];
    if (method === "HTTP.POST") { plug.posts.push(p); return [{ code: plug.postCode }, 0]; }
    throw new Error("unexpected call: " + method);
  }
  const Shelly = {
    getComponentStatus: () => ({ unixtime: plug.now }),
    call: (method, params, callback) => {
      queue.push(() => { const a = answer(method, params); if (callback) callback(a[0], a[1], a[2]); });
      if (queue.length > 5) throw new Error("more than 5 calls in progress");   // the plug's limit
    },
  };
  const Timer = { set: (ms, repeat, callback) => plug.timers.push({ ms, repeat, callback }) };

  plug.settle = () => { while (queue.length) queue.shift()(); };
  const run = new Function("Shelly", "Timer", "print", SOURCE + "\nreturn { fetchCalendar, check, encode, decode };");
  plug.script = run(Shelly, Timer, (...args) => plug.log.push(args.join(" ")));
  plug.settle();
  plug.fetch = (reply) => { plug.reply = reply; plug.script.fetchCalendar(); plug.settle(); };
  plug.checkAt = (now) => { plug.now = now; plug.script.check(); plug.settle(); };
  plug.retries = () => plug.timers.filter((t) => !t.repeat);
}

const json = (code, body) => ({ code, body: JSON.stringify(body) });
const reminder = (id) => ({ id, url: "https://ntfy.example", body: '{"topic":"t"}' });

function equal(got, expected) {
  const g = JSON.stringify(got), e = JSON.stringify(expected);
  if (g !== e) throw new Error("got " + g + ", expected " + e);
}

const tests = {
  "switches only when an interval starts or ends"() {
    const p = new Plug({ now: 800, reply: json(200, { i: [[900, 1100]] }) });
    equal(p.switched, [false]);
    [899, 900, 1000, 1099, 1100, 1200].forEach(p.checkAt);
    equal(p.switched, [false, true, false]);
  },
  "waits for the clock to be set"() {
    const p = new Plug({ now: null, reply: json(200, { i: [[900, 1100]] }) });
    equal(p.switched, []);
    p.checkAt(1000);
    equal(p.switched, [true]);
  },
  "follows a moved event"() {
    const p = new Plug({ reply: json(200, { i: [[900, 1100]] }) });
    p.fetch(json(200, { i: [[2000, 2100]] }));
    p.checkAt(2000);
    equal(p.switched, [true, false, true]);
  },
  "keeps the calendar after failures and bad replies"() {
    const p = new Plug({ reply: json(200, { i: [[900, 1100]] }) });
    [null, json(502, { error: "x" }), json(200, {}), json(200, { i: null }), json(200, { i: [[1]] }),
      json(200, { i: [["a", "b"]] }), { code: 403, body: "forbidden" }, { code: 200, body: "not json" }].forEach(p.fetch);
    equal(p.switched, [true]);
    p.checkAt(1100);
    equal(p.switched, [true, false]);
  },
  "retries a failed fetch, one retry at a time"() {
    const p = new Plug();
    p.fetch(null);
    equal(p.retries().length, 1);
    p.reply = json(200, { i: [[900, 1100]] });
    p.retries()[0].callback();
    p.settle();
    equal(p.switched, [true]);
    p.fetch(null);
    equal(p.retries().length, 2);
  },
  "remembers the calendar after an offline reboot"() {
    const before = new Plug({ now: 800, reply: json(200, { i: [[900, 1100], [2000, 2100]] }) });
    const after = new Plug({ now: 1000, kvs: before.kvs });
    equal(after.switched, [true]);
    after.checkAt(2050);
    equal(after.switched, [true]);
    after.checkAt(2100);
    equal(after.switched, [true, false]);
  },
  "survives unreadable storage"() {
    const p = new Plug({ kvs: { calsync: "1,x,y" }, reply: json(200, { i: [[900, 1100]] }) });
    equal(p.switched, [true]);
  },
  "stores as many intervals as fit, and only when changed"() {
    const i = [];
    for (let k = 0; k < 20; k++) i.push([1797397800 + k * 9000, 1797399900 + k * 9000]);
    const p = new Plug({ reply: json(200, { i }) });
    p.fetch(json(200, { i }));
    equal(p.kvsWrites, 1);
    const stored = p.script.decode(p.kvs.calsync);
    equal(stored, i.slice(0, stored.length));
    equal(stored.length >= 15, true);
    equal(p.script.decode(p.script.encode([])), []);
  },
  "sends a reminder once, also after a reboot"() {
    const reply = json(200, { i: [], n: reminder("a") });
    const p = new Plug({ reply });
    equal(p.posts, [{ url: "https://ntfy.example", body: '{"topic":"t"}', content_type: "application/json", timeout: 15 }]);
    p.fetch(reply);
    equal(p.posts.length, 1);
    equal(new Plug({ reply, kvs: p.kvs }).posts.length, 0);
    p.fetch(json(200, { i: [], n: reminder("b") }));
    equal(p.posts.length, 2);
  },
  "repeats a failed reminder"() {
    const p = new Plug();
    const reply = json(200, { i: [], n: reminder("a") });
    p.postCode = 429;
    p.fetch(reply);
    p.postCode = 200;
    p.fetch(reply);
    p.fetch(reply);
    equal(p.posts.length, 2);
  },
  "sends a reminder that comes with an error"() {
    const p = new Plug({ reply: json(502, { error: "x", n: reminder("a") }) });
    equal(p.posts.length, 1);
    equal(p.switched, []);
  },
};

let failed = 0;
for (const name in tests) {
  try {
    tests[name]();
    out("ok   " + name);
  } catch (e) {
    failed++;
    out("FAIL " + name + ": " + e.message);
  }
}
out(failed ? failed + " failed" : "all passed");
