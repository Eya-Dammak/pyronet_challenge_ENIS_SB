"""Discrete-event simulation kernel, LoRa channel model and the Sim facade that
wires nodes, gateway and central platform together (and exposes the controls)."""
import heapq
import itertools
import json
import math
import os
import random
import threading
from collections import deque

from . import config as C
from . import lora
from .world import World
from .node import Node
from .remote import RemoteNode
from .gateway import Gateway
from .central import Central


class _Ev:
    __slots__ = ("t", "n", "fn", "args", "cancelled")

    def __init__(self, t, n, fn, args):
        self.t, self.n, self.fn, self.args, self.cancelled = t, n, fn, args, False

    def __lt__(self, o):
        return (self.t, self.n) < (o.t, o.n)


class Channel:
    """868 MHz LoRa medium: airtime, path loss, fading, collisions with capture effect."""

    def __init__(self, sim):
        self.sim = sim
        self.active = []
        self.extra_loss_db = 0.0
        self.last_raw = {}
        self.raw_hist = {}

    def dist_to_gw(self, node):
        return math.hypot(node.x - C.GATEWAY_POS[0], node.y - C.GATEWAY_POS[1])

    def uplink(self, node, raw, sf=C.LORA_SF, t0=None):
        sim = self.sim
        at = lora.airtime(len(raw), sf)
        t0 = sim.t if t0 is None else min(t0, sim.t)
        rec = {"t0": t0, "t1": t0 + at, "node": node.id, "sf": sf,
               "rssi": lora.rssi_dbm(self.dist_to_gw(node)) - self.extra_loss_db}
        self.active = [r for r in self.active if r["t1"] > sim.t - 5]
        self.active.append(rec)
        sim.metrics["uplinks"] += 1
        sim.metrics["airtime_up"] += at
        self.last_raw[node.id] = raw
        self.raw_hist.setdefault(node.id, deque(maxlen=6)).append(raw)
        sim.pulse("up", "N%d" % node.id, "GW", "alert" if (raw[15] >> 5) & 1 else "data")
        sim.after(max(0.0, rec["t1"] - sim.t), self._uplink_done, rec, raw, node)
        return at

    def _uplink_done(self, rec, raw, node):
        sim = self.sim
        for o in self.active:
            if o is not rec and o["t0"] < rec["t1"] and o["t1"] > rec["t0"] and o["sf"] == rec["sf"]:
                if rec["rssi"] - o["rssi"] < C.CAPTURE_DB:
                    sim.metrics["lost_collision"] += 1
                    sim.log("RADIO", "warn", "Collision: packet from node %d lost" % node.id)
                    return
        per = lora.packet_error_rate(self.dist_to_gw(node), rec["sf"], self.extra_loss_db)
        if sim.rng.random() < per:
            sim.metrics["lost_fading"] += 1
            sim.log("RADIO", "warn", "Packet from node %d lost (fading, RSSI %.0f dBm)" % (node.id, rec["rssi"]))
            return
        sim.gateway.on_radio(raw, rec["rssi"])

    def inject(self, raw, label):
        """Attacker transmission heard by the gateway (replay / forged frame)."""
        self.sim.pulse("up", "ATK", "GW", "attack")
        self.sim.log("ATTACK", "warn", "Attacker injected a %s frame" % label)
        self.sim.gateway.on_radio(raw, -90.0)

    def downlink(self, node, raw):
        """Gateway -> node. Delivered only if the node's receive window is open."""
        sim = self.sim
        at = lora.airtime(len(raw), C.LORA_SF)
        sim.metrics["airtime_down"] += at
        sim.pulse("down", "GW", "N%d" % node.id, "cmd")
        sim.after(at, self._downlink_done, node, raw, at)

    def _downlink_done(self, node, raw, at):
        sim = self.sim
        if getattr(node, "remote", False):
            per = lora.packet_error_rate(self.dist_to_gw(node), C.LORA_SF, self.extra_loss_db)
            if sim.rng.random() < per:
                sim.metrics["downlink_missed"] += 1
                return
            node.mailbox.append({"raw": raw.hex(), "t_end": sim.t, "at": at})
            return
        if not node.alive:
            return
        if node.rx_open_until < sim.t - at:        # receiver was asleep
            sim.metrics["downlink_missed"] += 1
            sim.log("RADIO", "warn", "Downlink to node %d missed: receive window closed" % node.id)
            return
        per = lora.packet_error_rate(self.dist_to_gw(node), C.LORA_SF, self.extra_loss_db)
        if sim.rng.random() < per:
            sim.metrics["downlink_missed"] += 1
            return
        node.on_downlink(raw)


class Sim:
    def __init__(self, seed=7, data_dir=None, autostart=True, remote=()):
        self.remote = set(int(i) for i in remote)       # node ids served by agents on other PCs
        self.epoch = 0
        self.seed = seed
        self.data_dir = data_dir
        self.lock = threading.RLock()
        self.speed = 10.0
        self.paused = False
        self.reset(autostart)

    # ------------------------------------------------------------------ kernel
    def reset(self, autostart=True):
        with self.lock:
            self.rng = random.Random(self.seed)
            self.t = 0.0
            self._q = []
            self._n = itertools.count()
            self._logid = itertools.count(1)
            self._pulseid = itertools.count(1)
            self.logbuf = deque(maxlen=500)
            self.pulses = deque(maxlen=60)
            self.metrics = {k: 0 for k in ("uplinks", "lost_collision", "lost_fading", "downlink_missed", "retransmissions",
                                           "set_mode_applied", "duty_blocked", "rejected_packets", "duplicates_gw",
                                           "duplicates_central", "sms_sent", "sms_failed", "sync_events")}
            self.metrics["airtime_up"] = 0.0
            self.metrics["airtime_down"] = 0.0
            self.metrics["set_mode_latency"] = []
            self.set_mode_requested = {}
            self.links = {"internet": True, "cell": True}
            self.world = World()
            self.channel = Channel(self)
            self.central = Central(self, self.data_dir)
            self.gateway = Gateway(self)
            self.epoch += 1
            self.nodes = {i: (RemoteNode if i in self.remote else Node)(self, i, x, y, off) for i, (x, y, off) in C.NODE_LAYOUT.items()}
            self.scenario = None
            self.banner = None
            self.log("SIM", "info", "Simulation started at %s (3 nodes, 1 gateway, 1 central platform)" % self.clock_str())
            if self.remote:
                self.log("NET", "info", "Distributed mode: waiting for node agent(s) %s" % ", ".join("node %d" % i for i in sorted(self.remote)))
            for n in self.nodes.values():
                n.start()
            self.gateway.start()

    def at(self, t, fn, *args):
        ev = _Ev(max(t, self.t), next(self._n), fn, args)
        heapq.heappush(self._q, ev)
        return ev

    def after(self, dt, fn, *args):
        return self.at(self.t + dt, fn, *args)

    def run_until(self, t_end):
        with self.lock:
            while self._q and self._q[0].t <= t_end:
                ev = heapq.heappop(self._q)
                if ev.cancelled:
                    continue
                self.t = ev.t
                ev.fn(*ev.args)
            self.t = max(self.t, t_end)

    def advance(self, real_dt):
        if self.paused:
            return
        self.run_until(self.t + real_dt * self.speed)

    # ------------------------------------------------------------------ logging
    def clock_str(self, t=None):
        s = int(C.START_CLOCK + (self.t if t is None else t))
        return "%02d:%02d:%02d" % ((s // 3600) % 24, (s // 60) % 60, s % 60)

    def log(self, src, level, text):
        self.logbuf.append({"id": next(self._logid), "t": round(self.t, 1), "clock": self.clock_str(),
                            "src": src, "lvl": level, "text": text})

    def pulse(self, kind, src, dst, label):
        self.pulses.append({"id": next(self._pulseid), "kind": kind, "src": src, "dst": dst, "label": label})

    # ------------------------------------------------------------------ controls
    def control(self, action, **kw):
        with self.lock:
            fn = getattr(self, "_c_" + action, None)
            if fn is None:
                return {"ok": False, "error": "unknown action %s" % action}
            res = fn(**kw)
            return {"ok": True, **(res or {})}

    def _c_ignite(self, x=380.0, y=330.0):
        self.world.ignite(x, y, self.t)
        self.log("ACTOR", "alert", "FIRE ignited at (%d m, %d m)" % (x, y))

    def _c_extinguish(self):
        self.world.extinguish(self.t)
        self.log("ACTOR", "info", "Fire extinguished by responders")

    def _c_source(self, node=2, kind="barbecue", duration=240):
        self.world.add_source(node, kind, self.t, float(duration))
        self.log("ACTOR", "warn", "False-alarm source '%s' next to node %s for %ds" % (kind, node, duration))

    def _c_node_fault(self, node, fault, on=True):
        n = self.nodes[int(node)]
        n.set_fault(fault, on)
        self.log("ACTOR", "warn" if on else "info", "Node %s sensor fault '%s' %s" % (node, fault, "injected" if on else "cleared"))

    def _c_node_kill(self, node):
        self.nodes[int(node)].kill("destroyed / power loss")

    def _c_node_revive(self, node):
        self.nodes[int(node)].revive()

    def _c_link(self, which, up):
        up = bool(up)
        if which in ("internet", "cell"):
            self.links[which] = up
            self.log("LINK", "ok" if up else "err", "%s %s" % ({"internet": "Internet / backhaul", "cell": "Cellular (2G) coverage"}[which], "restored" if up else "LOST"))
        elif which == "pi":
            self.gateway.set_pi(up)
        elif which == "board":
            self.gateway.set_board(up)

    def _c_wind(self, wind_from=None, speed=None):
        if wind_from is not None:
            self.world.wind_from = float(wind_from) % 360
        if speed is not None:
            self.world.wind_speed = max(0.0, float(speed))

    def _c_humidity(self, value):
        self.world.humidity = float(value)

    def _c_cloudy(self, on):
        self.world.cloudy = bool(on)

    def _c_speed(self, value):
        self.speed = max(0.1, min(float(value), 30.0 if self.remote else 7200.0))   # LAN agents stay in step up to 30x

    def _c_pause(self, on):
        self.paused = bool(on)

    def _c_radio_loss(self, db):
        self.channel.extra_loss_db = float(db)
        self.log("LINK", "warn", "Extra radio attenuation set to %.0f dB" % float(db))

    def _c_param(self, name, value):
        g = self.gateway
        if name == "quorum":
            g.quorum = max(2, min(3, int(value)))      # an isolated node must never confirm
        elif name == "window":
            g.window = float(value)
        elif name == "siren_on":
            g.siren_on = value
        else:
            return {"ok": False}
        self.log("CONFIG", "info", "Gateway parameter %s = %s" % (name, value))

    def _c_attack(self, kind="forged", node=1):
        node = int(node)
        n = self.nodes[node]
        if kind == "replay":
            h = self.channel.raw_hist.get(node)
            if not h:
                return
            self.channel.inject(h[0], "REPLAYED (old, validly signed)")
        else:
            body = bytearray(self.channel.last_raw.get(node, bytes(lora.PACKET_LEN)))
            body[14] = 79
            body[15] = (body[15] & 0xFC) | 2
            self.channel.inject(bytes(body), "FORGED (score 79, bad MAC)")

    def _c_operator(self, where="central", action="confirm", incident=None):
        if where == "gateway":
            return self.gateway.operator_action(action, incident, origin="gateway console")
        return self.central.operator_action(incident, action)

    def _c_scenario(self, name):
        from .scenarios import start_scenario
        start_scenario(self, name)

    def _c_reset(self):
        spd = self.speed
        self.reset()
        self.speed = spd

    def note_set_mode_applied(self, nid, cid, mode):
        self.metrics["set_mode_applied"] += 1
        req_t = self.set_mode_requested.pop((nid, cid), None)
        if req_t is not None:
            lat = self.t - req_t
            self.metrics["set_mode_latency"].append(round(lat, 1))
            self.log("NODE%d" % nid, "info", "Node %d applied SET_MODE=%s at its receive window (latency %.1f s)" % (nid, C.MODE_NAMES[mode], lat))

    # ------------------------------------------------------------------ network endpoints used by node agents
    def net_sync(self, req):
        with self.lock:
            nid = int(req["node"])
            n = self.nodes.get(nid)
            if not isinstance(n, RemoteNode):
                return {"ok": False, "error": "node %d is not a remote node on this centre (start the centre with --remote %d)" % (nid, nid)}
            was = n.connected
            if req.get("status") is not None:                  # first call is a hello without status
                n.apply(req["status"], req.get("host", "?"))
                if not was:
                    self.log("NET", "ok", "Node %d agent connected from %s" % (nid, n.host))
            for ev in req.get("events", []):
                kind = ev[0]
                if kind == "log":
                    self.log(ev[1], ev[2], ev[3])
                elif kind == "metric":
                    self.metrics[ev[1]] += ev[2]
                elif kind == "set_mode_applied":
                    self.note_set_mode_applied(nid, ev[1], ev[2])
            return {"ok": True, "t": self.t, "speed": self.speed, "paused": self.paused, "epoch": self.epoch,
                    "world": self.world.to_dict(), "downlinks": n.take_mailbox(), "cmds": n.take_cmds()}

    def net_uplink(self, req):
        with self.lock:
            n = self.nodes.get(int(req["node"]))
            if not isinstance(n, RemoteNode):
                return {"ok": False}
            if req.get("epoch") != self.epoch:
                return {"ok": False, "error": "stale epoch"}
            self.channel.uplink(n, bytes.fromhex(req["raw"]), t0=float(req["t0"]))
            return {"ok": True}

    # ------------------------------------------------------------------ snapshot for the UI
    def snapshot(self):
        with self.lock:
            nodes = []
            for n in self.nodes.values():
                nodes.append({
                    "id": n.id, "x": n.x, "y": n.y, "alive": n.alive, "mode": n.mode, "level": n.level, "score": n.score,
                    "evidence": n.evidence, "batt": round(n.batt_pct, 1), "mah": round(n.mah),
                    "autonomy_days": None if n.autonomy_days() is None else round(n.autonomy_days(), 1),
                    "degraded": sorted(n.degraded), "faults": sorted(n.faults), "low_batt": n.low_batt,
                    "last": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in n.last.items()},
                    "tx": n.tx_count, "duty_pct": round(n.duty_pct, 3), "seq": n.seq,
                    "clock_offset": n.clock_offset,
                    "remote": bool(getattr(n, "remote", False)), "connected": getattr(n, "connected", True),
                    "host": getattr(n, "host", None),
                    "chart": [[round(a, 0), b, round(c, 1), round(d, 1), round(e, 2)] for a, b, c, d, e in list(n.chart)[-90:]],
                })
            m = dict(self.metrics)
            m["set_mode_latency"] = list(m["set_mode_latency"])[-8:]
            m["airtime_up"] = round(m["airtime_up"], 2)
            m["airtime_down"] = round(m["airtime_down"], 2)
            return {
                "t": round(self.t, 1), "clock": self.clock_str(), "speed": self.speed, "paused": self.paused,
                "world": self.world.snapshot(self.t),
                "geometry": {"w": C.WORLD_W, "h": C.WORLD_H, "gateway": C.GATEWAY_POS, "village": C.VILLAGE_POS,
                             "village_name": C.VILLAGE_NAME},
                "links": dict(self.links), "radio_loss_db": self.channel.extra_loss_db,
                "nodes": nodes, "gateway": self.gateway.snapshot(), "central": self.central.snapshot(),
                "metrics": m, "log": list(self.logbuf)[-160:], "pulses": list(self.pulses)[-20:],
                "banner": self.banner, "scenario": self.scenario, "remote_ids": sorted(self.remote),
            }
