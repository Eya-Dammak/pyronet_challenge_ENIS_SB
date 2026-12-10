"""Central coordination platform (report 4.7): ingest + de-duplicate, store, manage
incidents from detection to closure, keep an audit log. It complements the gateway and
never replaces its decisions."""
import csv
import json
import os
from collections import deque


class Central:
    STATUSES = ("NEW", "ACKNOWLEDGED", "CONFIRMED_BY_OPERATOR", "FALSE_ALARM", "CLOSED")

    def __init__(self, sim, data_dir=None):
        self.sim = sim
        self.data_dir = data_dir
        self.seen = set()
        self.events_total = 0
        self.nodes = {}                       # latest telemetry per node
        self.history = {}                     # node -> deque of (t, score)
        self.incidents = {}                   # id -> record (auto level distinct from operational status)
        self.audit = deque(maxlen=400)
        self.pending_cmds = []
        self.last_event_t = None
        self.labels = []
        if data_dir:
            os.makedirs(data_dir, exist_ok=True)
            for f in ("audit.jsonl", "labels.csv"):
                p = os.path.join(data_dir, f)
                if os.path.exists(p):
                    os.remove(p)

    # ------------------------------------------------------------------ ingest
    def ingest(self, ev):
        sim = self.sim
        if ev["id"] in self.seen:
            sim.metrics["duplicates_central"] += 1
            return False
        self.seen.add(ev["id"])
        self.events_total += 1
        self.last_event_t = sim.t
        typ, p = ev["type"], ev["payload"]
        if typ == "telemetry":
            self.nodes[p["node"]] = dict(p, t=ev["t"], clock=ev["clock"])
            self.history.setdefault(p["node"], deque(maxlen=120)).append((ev["t"], p["score"]))
        elif typ == "incident":
            rec = self.incidents.get(p["id"])
            if rec is None:
                rec = {"status": "NEW", "history": []}
                self.incidents[p["id"]] = rec
                self._audit(ev, "incident %s created (automatic level: %s)" % (p["id"], p["state"]))
            elif rec.get("auto", {}).get("state") != p["state"]:
                self._audit(ev, "incident %s automatic state -> %s" % (p["id"], p["state"]))
            rec["auto"] = {k: p[k] for k in ("state", "origin", "clock_open", "score", "centroid", "uncertainty_m", "direction",
                                             "village_eta_min", "confirm_source", "reporting_nodes", "silent") if k in p}
            rec["last_update"] = ev["clock"]
        elif typ == "operator":
            rec = self.incidents.get(p["incident"])
            if rec is not None:
                rec["status"] = {"confirm": "CONFIRMED_BY_OPERATOR", "false_alarm": "FALSE_ALARM", "close": "CLOSED"}.get(p["action"], rec["status"])
            self._audit(ev, "human decision on %s: %s (via %s)" % (p["incident"], p["action"], p.get("origin")))
            if p.get("label"):
                self._label(p["incident"], p["label"], p)
        elif typ in ("silent_node", "sensor_degraded", "security", "sms"):
            self._audit(ev, "%s %s" % (typ, json.dumps(p)))
        if typ != "telemetry":
            self._audit(ev, None)
        return True

    def _audit(self, ev, text):
        if text is None:
            return
        rec = {"t": ev["t"], "clock": ev["clock"], "text": text}
        self.audit.append(rec)
        if self.data_dir:
            with open(os.path.join(self.data_dir, "audit.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _label(self, inc_id, label, p):
        """Operator decisions become labelled examples for threshold recalibration / retraining (5.7, 5.8)."""
        row = {"incident": inc_id, "label": label, "clock": self.sim.clock_str()}
        self.labels.append(row)
        if self.data_dir:
            path = os.path.join(self.data_dir, "labels.csv")
            new = not os.path.exists(path)
            with open(path, "a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(row))
                if new:
                    w.writeheader()
                w.writerow(row)

    # ------------------------------------------------------------------ operator at the central dashboard
    def operator_action(self, incident, action):
        sim = self.sim
        if incident not in self.incidents:
            return {"ok": False, "error": "unknown incident"}
        sim.log("CENTRAL", "info", "Operator action at central: %s on %s" % (action, incident))
        if action == "ack":
            self.incidents[incident]["status"] = "ACKNOWLEDGED"
            ev = {"id": "central-%d" % self.events_total, "type": "operator", "t": round(sim.t, 1), "clock": sim.clock_str(),
                  "payload": {"incident": incident, "action": "ack", "origin": "central platform"}}
            self._audit(ev, "human acknowledged %s at central" % incident)
            return {}
        self.pending_cmds.append({"incident": incident, "action": action})
        if not (sim.links["internet"] and sim.gateway.pi_alive):
            sim.log("CENTRAL", "warn", "Gateway unreachable: command '%s' queued until the link returns" % action)
        return {}

    def take_commands(self):
        cmds, self.pending_cmds = self.pending_cmds, []
        return cmds

    def snapshot(self):
        sim = self.sim
        return {
            "online": sim.links["internet"] and sim.gateway.pi_alive,
            "events_total": self.events_total,
            "last_event_age": None if self.last_event_t is None else round(sim.t - self.last_event_t, 0),
            "nodes": {str(k): v for k, v in self.nodes.items()},
            "incidents": [dict(v, id=k) for k, v in self.incidents.items()][-6:],
            "audit": list(self.audit)[-30:],
            "labels": self.labels[-6:],
        }
