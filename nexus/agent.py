"""Node agent: runs ONE field node on its own PC and talks to the centre over the LAN.

The node code is exactly the same as in the single-process simulator (node.py). What changes:
  * its "radio" is an HTTP call to the centre, which applies airtime, fading and collisions;
  * its sensors read the world (fire, wind, barbecue...) that the centre sends every 0.2 s;
  * time is the centre's simulated clock, so speed and pause follow the dashboard.
It also serves a small page on this PC (default http://127.0.0.1:8800) showing the node and
letting you trigger false-alarm sources, sensor faults or a power cut right here."""
import heapq
import itertools
import json
import queue
import random
import socket
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config as C
from . import lora
from .engine import _Ev
from .node import Node
from .world import World


class MetricProxy(dict):
    """Looks like sim.metrics for node.py; every increment is also queued to be sent to the centre."""

    def __init__(self, outbox):
        super().__init__()
        self._ob = outbox

    def __missing__(self, key):
        return 0

    def __setitem__(self, key, value):
        old = self.get(key, 0)
        super().__setitem__(key, value)
        if isinstance(value, (int, float)) and isinstance(old, (int, float)) and value != old:
            self._ob.append(("metric", key, value - old))


class RemoteChannel:
    def __init__(self, agent):
        self.agent = agent

    def uplink(self, node, raw, sf=C.LORA_SF):
        at = lora.airtime(len(raw), sf)
        self.agent.uplinkq.put({"node": node.id, "raw": raw.hex(), "t0": self.agent.sim.t, "epoch": self.agent.epoch})
        return at


class AgentSim:
    """The slice of Sim that node.py uses."""

    def __init__(self, agent, t0, seed):
        self.agent = agent
        self.t = t0
        self._q = []
        self._n = itertools.count()
        self.rng = random.Random(seed)
        self.world = World()
        self.outbox = []
        self.metrics = MetricProxy(self.outbox)
        self.set_mode_requested = {}
        self.channel = RemoteChannel(agent)
        self.local_log = deque(maxlen=60)

    def at(self, t, fn, *args):
        ev = _Ev(max(t, self.t), next(self._n), fn, args)
        heapq.heappush(self._q, ev)
        return ev

    def after(self, dt, fn, *args):
        return self.at(self.t + dt, fn, *args)

    def run_until(self, t_end):
        while self._q and self._q[0].t <= t_end:
            ev = heapq.heappop(self._q)
            if ev.cancelled:
                continue
            self.t = ev.t
            ev.fn(*ev.args)
        self.t = max(self.t, t_end)

    def clock_str(self):
        s = int(C.START_CLOCK + self.t)
        return "%02d:%02d:%02d" % ((s // 3600) % 24, (s // 60) % 60, s % 60)

    def log(self, src, level, text):
        self.outbox.append(("log", src, level, text))
        self.local_log.append({"clock": self.clock_str(), "lvl": level, "text": text})

    def note_set_mode_applied(self, nid, cid, mode):
        self.outbox.append(("set_mode_applied", cid, mode))

    def pulse(self, *a):
        pass


class Agent:
    def __init__(self, nid, center, token=None, ui_port=8800, ui_host="127.0.0.1", seed=1):
        if nid not in C.NODE_LAYOUT:
            raise SystemExit("node id must be one of %s" % sorted(C.NODE_LAYOUT))
        self.nid, self.token, self.seed = nid, token, seed
        self.base = "http://" + center.replace("http://", "").rstrip("/")
        self.ui_port, self.ui_host = ui_port, ui_host
        self.lock = threading.RLock()
        self.host = socket.gethostname()
        self.sim = None
        self.node = None
        self.epoch = None
        self.uplinkq = queue.Queue()
        self.t_ref, self.mono_ref, self.speed, self.paused = 0.0, time.monotonic(), 1.0, False
        self.connected = False
        self.last_ok = 0.0
        self.error = None

    # ---------------------------------------------------------------- HTTP to the centre
    def _post(self, path, payload, timeout=2.5):
        req = urllib.request.Request(self.base + path, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "X-Token": self.token or ""})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    # ---------------------------------------------------------------- time and node lifecycle
    def est_t(self):
        return self.t_ref if self.paused else self.t_ref + (time.monotonic() - self.mono_ref) * self.speed

    def _build(self, t, epoch):
        x, y, off = C.NODE_LAYOUT[self.nid]
        while not self.uplinkq.empty():
            self.uplinkq.get_nowait()
        self.sim = AgentSim(self, t, self.seed * 100 + self.nid)
        self.node = Node(self.sim, self.nid, x, y, off)
        self.node.start()
        self.epoch = epoch

    def _apply_reply(self, r):
        with self.lock:
            if self.sim is None or r["epoch"] != self.epoch:
                self._build(r["t"], r["epoch"])
            self.t_ref, self.mono_ref, self.speed, self.paused = r["t"], time.monotonic(), r["speed"], r["paused"]
            self.sim.world.load_dict(r["world"])
            n = self.node
            for d in r["downlinks"]:
                if n.alive and n.rx_open_until >= d["t_end"] - d["at"] - 0.05:
                    n.on_downlink(bytes.fromhex(d["raw"]))
                else:
                    self.sim.metrics["downlink_missed"] += 1
                    self.sim.log("RADIO", "warn", "Downlink to node %d missed: receive window closed" % self.nid)
            for c in r["cmds"]:
                if c["type"] == "kill":
                    n.kill("destroyed / power cut (command from the dashboard)")
                elif c["type"] == "revive":
                    n.revive()
                elif c["type"] == "fault":
                    n.set_fault(c["fault"], c["on"])

    # ---------------------------------------------------------------- threads
    def _sim_loop(self):
        while True:
            time.sleep(0.05)
            with self.lock:
                if self.sim is not None:
                    try:
                        self.sim.run_until(self.est_t())
                    except Exception as e:                      # keep the node alive, show the problem
                        self.error = "internal: %r" % (e,)

    def _sync_loop(self):
        while True:
            try:
                with self.lock:
                    evs = list(self.sim.outbox) if self.sim else []
                    status = self.node.export_status() if self.node else None
                r = self._post("/net/sync", {"node": self.nid, "host": self.host, "status": status, "events": evs})
                if not r.get("ok"):
                    self.connected, self.error = False, r.get("error")
                else:
                    with self.lock:
                        if self.sim is not None and r["epoch"] == self.epoch:
                            del self.sim.outbox[:len(evs)]
                    self._apply_reply(r)
                    self.connected, self.error, self.last_ok = True, None, time.monotonic()
            except Exception as e:
                self.connected = False
                self.error = "cannot reach the centre at %s (%s)" % (self.base, getattr(e, "reason", e))
            time.sleep(0.2)

    def _uplink_loop(self):
        while True:
            item = self.uplinkq.get()
            try:
                self._post("/net/uplink", item)
            except Exception:
                pass                                            # frame lost: a real radio would not know either

    # ---------------------------------------------------------------- local page
    def state(self):
        with self.lock:
            st = self.node.export_status() if self.node else None
            log = list(self.sim.local_log)[-14:] if self.sim else []
            clock = self.sim.clock_str() if self.sim else "--:--:--"
        return {"node": self.nid, "host": self.host, "center": self.base, "connected": self.connected,
                "error": self.error, "clock": clock, "status": st, "log": log, "speed": self.speed, "paused": self.paused}

    def act(self, req):
        a = req.get("action")
        if a == "source":
            kind = req.get("kind", "barbecue")
            return self._post("/api/control", {"action": "source", "node": self.nid, "kind": kind, "duration": 150 if kind == "sun" else 200})
        if a in ("kill", "revive"):
            return self._post("/api/control", {"action": "node_" + a, "node": self.nid})
        if a == "fault":
            on = bool(req.get("on", True))
            return self._post("/api/control", {"action": "node_fault", "node": self.nid, "fault": req["fault"], "on": on})
        return {"ok": False, "error": "unknown action"}

    def start_background(self):
        for target in (self._sim_loop, self._sync_loop, self._uplink_loop):
            threading.Thread(target=target, daemon=True).start()

    def run(self):
        self.start_background()
        agent = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.startswith("/state"):
                    return self._send(200, json.dumps(agent.state()).encode(), "application/json")
                if self.path == "/":
                    return self._send(200, NODE_PAGE.replace("__NID__", str(agent.nid)).encode("utf-8"), "text/html; charset=utf-8")
                self._send(404, b"not found", "text/plain")

            def do_POST(self):
                if self.path != "/act":
                    return self._send(404, b"not found", "text/plain")
                n = int(self.headers.get("Content-Length", 0))
                try:
                    res = agent.act(json.loads(self.rfile.read(n) or b"{}"))
                except Exception as e:
                    res = {"ok": False, "error": str(e)}
                self._send(200, json.dumps(res).encode(), "application/json")

        srv = ThreadingHTTPServer((self.ui_host, self.ui_port), H)
        srv.daemon_threads = True
        print("Node %d agent: linking to the centre at %s" % (self.nid, self.base))
        print("This node's own page: http://%s:%d   (Ctrl+C to stop)" % (self.ui_host if self.ui_host != "0.0.0.0" else "127.0.0.1", self.ui_port))
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            print("\nbye")


NODE_PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Node __NID__</title>
<style>
:root{--ink:#17241f;--muted:#5d6c64;--line:#c4cdbf;--ok:#3c8d5a;--vig:#c9a227;--alert:#e07b00}
*{box-sizing:border-box}body{margin:0;font:15px/1.4 system-ui,"Segoe UI",Arial,sans-serif;background:#e4eadf;color:var(--ink)}
header{background:var(--ink);color:#eaf0e6;padding:12px 18px;display:flex;gap:14px;align-items:baseline;flex-wrap:wrap}
header h1{margin:0;font:600 22px "Bahnschrift","Segoe UI Semibold",Arial,sans-serif}header .c{margin-left:auto;font-family:ui-monospace,Consolas,monospace;font-size:18px}
main{max-width:760px;margin:14px auto;padding:0 14px;display:grid;gap:12px}
.p{background:#f6f8f3;border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.big{display:flex;align-items:center;gap:16px;border-left:10px solid var(--ok)}.big.l1{border-left-color:var(--vig)}.big.l2{border-left-color:var(--alert)}.big.dead{border-left-color:#8a948e;background:#eceeea}
.score{font:600 54px/1 "Bahnschrift",Arial,sans-serif}.lv{font:600 24px "Bahnschrift",Arial,sans-serif}
.vals{display:grid;grid-template-columns:repeat(2,1fr);gap:6px 20px}.vals div{font-size:17px}.vals small{color:var(--muted);display:block;font-size:12px}.hot{color:#c62828;font-weight:600}
.chip{display:inline-block;padding:1px 9px;border-radius:10px;font-size:13px;background:#e3e8df;border:1px solid var(--line)}.chip.ok{background:#dcefe2;border-color:#a6d0b3;color:#1d5a35}.chip.bad{background:#f6cfcb;border-color:#dc9a94;color:#8f1d1d}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:#fff;border-radius:4px;padding:6px 11px;margin:0 6px 6px 0}button:hover{background:#eef3ea}button.on{background:var(--ink);color:#fff}button.danger{border-color:#d9a0a0;color:#8f1d1d}
h2{font:600 16px "Bahnschrift",Arial,sans-serif;margin:0 0 8px}#log{font:12px ui-monospace,Consolas,monospace;max-height:210px;overflow:auto;background:#fff;border:1px solid var(--line);padding:5px 7px;border-radius:4px}
.warn{color:#8a4a00}.err{color:#a31616}.ok{color:#1d5a35}.bar{height:8px;background:#dde3da;border-radius:4px;overflow:hidden}.bar i{display:block;height:100%;background:var(--ok)}
</style></head><body>
<header><h1>Field node __NID__</h1><span id="host"></span><span id="link"></span><span class="c" id="clock"></span></header>
<main>
<div class="p big" id="big"><div class="score" id="score">0</div><div><div class="lv" id="lv">Normal</div><div id="mode" style="color:var(--muted)"></div></div></div>
<div class="p"><div class="vals" id="vals"></div>
<div style="margin-top:10px;font-size:13px">Battery <span id="bat"></span></div><div class="bar" style="margin-top:3px"><i id="batbar" style="width:100%"></i></div></div>
<div class="p"><h2>Make something happen next to this node</h2>
<button data-a="source" data-k="barbecue">Barbecue</button><button data-a="source" data-k="sun">Direct sunlight</button><button data-a="source" data-k="dust">Dust</button><br>
<button data-a="fault" data-f="co_fail">CO sensor fails</button><button data-a="fault" data-f="co_stuck">CO sensor stuck</button>
<button class="danger" data-a="kill">Cut power</button><button data-a="revive">Restore power</button>
<div style="font-size:12px;color:var(--muted)">The fire, wind and every other node are controlled from the dashboard on the centre PC.</div></div>
<div class="p"><h2>This node's log</h2><div id="log"></div></div>
</main>
<script>
const LV=["Normal","Vigilance","Alert"],MODE=["Normal","Vigilance","Fire"];let S=null;
const f=(v,d=1)=>v==null?"n/a":Number(v).toFixed(d),esc=s=>String(s).replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
async function tick(){try{S=await (await fetch("/state")).json();draw()}catch(e){document.getElementById("link").innerHTML='<span class="chip bad">this agent stopped</span>'}setTimeout(tick,500)}
function draw(){const s=S.status,L=s?s.last:{};
document.getElementById("host").textContent=S.host;document.getElementById("clock").textContent=S.clock;
document.getElementById("link").innerHTML=S.connected?'<span class="chip ok">linked to centre '+esc(S.center)+'</span>':'<span class="chip bad">not linked: '+esc(S.error||"waiting")+'</span>';
if(!s)return;const lv=s.alive?s.level:-1,big=document.getElementById("big");big.className="p big "+(s.alive?"l"+s.level:"dead");
document.getElementById("score").textContent=s.score;document.getElementById("lv").textContent=s.alive?LV[s.level]:"No power";
document.getElementById("mode").textContent=s.alive?MODE[s.mode]+" sampling mode, "+s.tx+(s.tx==1?" frame":" frames")+" sent":"";
const h=(v,t)=>v!=null&&v>=t?"hot":"";
document.getElementById("vals").innerHTML=s.alive?'<div><small>Temperature</small><span class="'+h(L.dtemp,4)+'">'+f(L.temp)+' °C</span></div><div><small>PM2.5</small><span class="'+h(L.dpm,35)+'">'+f(L.pm25,0)+' µg/m³</span></div><div><small>CO</small><span class="'+h(L.dco,5)+'">'+(L.co==null?"n/a":f(L.co))+' ppm</span></div><div><small>Flame sensor</small>'+(L.flame?"flame seen":"none")+'</div>'+(s.degraded.length?'<div><small>Sensor health</small><span class="hot">degraded: '+s.degraded.join(", ")+'</span></div>':""):"";
document.getElementById("bat").textContent=f(s.batt,0)+" %"+(s.autonomy?" · about "+f(s.autonomy)+" days left":"");document.getElementById("batbar").style.width=s.batt+"%";
document.querySelectorAll("button[data-f]").forEach(b=>b.classList.toggle("on",s.faults.includes(b.dataset.f)));
document.getElementById("log").innerHTML=S.log.slice().reverse().map(e=>'<div class="'+e.lvl+'">'+e.clock+" "+esc(e.text)+"</div>").join("")}
document.addEventListener("click",async e=>{const b=e.target.closest("button[data-a]");if(!b)return;const a=b.dataset.a;
const body={action:a,kind:b.dataset.k,fault:b.dataset.f,on:b.dataset.f?!(S.status&&S.status.faults.includes(b.dataset.f)):true};
await fetch("/act",{method:"POST",body:JSON.stringify(body)})});
tick();
</script></body></html>
"""
