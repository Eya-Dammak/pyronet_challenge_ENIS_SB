"""Local gateway (report 4.6, 5.5, 5.6).

Two layers, as in the report:
  * GATEWAY BOARD (ESP32/LoRa): radio, authentication, ACKs and the fail-safe siren path.
    It keeps working when the Raspberry Pi or the Internet are down.
  * RASPBERRY PI: decision engine (confirmation, localisation, direction, risk map),
    SIM800L SMS, local queue with deferred synchronisation to the central platform.
"""
import heapq
import math
import uuid

from . import config as C
from . import lora
from .world import wind_to_vector, bearing_deg, compass

LAT0, LON0 = 36.7600, 8.6600     # [SIM] reference point (Kroumirie, Jendouba) for lat/lon display


def to_latlon(x, y):
    lat = LAT0 + y / 111320.0
    lon = LON0 + x / (111320.0 * math.cos(math.radians(LAT0)))
    return round(lat, 5), round(lon, 5)


class Gateway:
    def __init__(self, sim):
        self.sim = sim
        self.x, self.y = C.GATEWAY_POS
        self.board_alive = True
        self.pi_alive = True
        # configurable decision parameters
        self.quorum = C.CONFIRM_QUORUM
        self.window = C.CONFIRM_WINDOW
        self.siren_on = "confirmed"          # or "alert" (the report is inconsistent on this, see README)
        # board state
        self.siren = False
        self.siren_reason = ""
        self.siren_since = None
        self.beacon = None
        self.last_seq = {}
        self.board_recent = {}               # nid -> (t, level)  for the fail-safe path
        # pi state
        self.views = {}
        self.current = None
        self.closed = []
        self.inc_counter = 0
        self.suppress_until = 0.0
        self.queue = []
        self.inflight = {}
        self.outbox = []
        self.mode_cmds = {}                  # nid -> list of request times (rate limit)
        self.cmd_id = 0
        self.rejected = {"bad MAC": 0, "replay": 0, "stale": 0, "other": 0}
        self.neighbours = {}
        for i, (xi, yi, _) in C.NODE_LAYOUT.items():
            self.neighbours[i] = [j for j, (xj, yj, _) in C.NODE_LAYOUT.items()
                                  if j != i and math.hypot(xi - xj, yi - yj) <= C.NEIGHBOUR_FACTOR * C.NOMINAL_SPACING]
        self._last_risk_t = -1e9
        self.risk = None
        self._weather = None

    def start(self):
        self.sim.after(5.0, self.tick)
        self.sim.after(7.0, self.sync_tick)
        self.sim.after(30.0, self.silent_check)

    # =========================================================== GATEWAY BOARD
    def set_board(self, up):
        self.board_alive = bool(up)
        self.sim.log("GW", "ok" if up else "err", "Gateway board %s" % ("back up" if up else "FAILED (no radio, no siren control)"))

    def set_pi(self, up):
        self.pi_alive = bool(up)
        self.sim.log("GW", "ok" if up else "err",
                     "Raspberry Pi %s" % ("back up: decision engine resumed" if up else "DOWN: board keeps radio + fail-safe siren"))

    def set_siren(self, on, reason):
        if on and not self.siren:
            self.siren, self.siren_reason, self.siren_since = True, reason, self.sim.t
            self.sim.log("GW", "alert", "SIREN ON (%s)" % reason)
            self.sim.pulse("siren", "GW", "GW", "siren")
        elif not on and self.siren:
            self.siren, self.siren_since = False, None
            self.sim.log("GW", "info", "Siren off (%s)" % reason)

    def on_radio(self, raw, rssi):
        sim = self.sim
        if not self.board_alive:
            sim.log("RADIO", "err", "Gateway board down: uplink lost")
            return
        rep, err = lora.decode(raw, C.NODE_KEYS)
        if err:
            self.rejected["bad MAC" if err == "bad MAC" else "other"] += 1
            sim.metrics["rejected_packets"] += 1
            sim.log("GW", "err", "REJECTED frame (%s): authentication failed" % err)
            self._event("security", {"reason": err})
            return
        nid, t = rep["node"], sim.t
        last = self.last_seq.get(nid)
        if last is not None:
            diff = (rep["seq"] - last) & 0xFFFF
            if diff == 0:
                sim.metrics["duplicates_gw"] += 1
                if rep["alert"]:
                    sim.after(1.0, self._send_ack, nid, rep["seq"])
                return
            if diff > 0x8000:
                self.rejected["replay"] += 1
                sim.metrics["rejected_packets"] += 1
                sim.log("GW", "err", "REJECTED node %d frame seq %d: replay (last seq %d)" % (nid, rep["seq"], last))
                self._event("security", {"reason": "replay", "node": nid})
                return
        self.last_seq[nid] = rep["seq"]
        if rep["alert"]:
            sim.after(1.0, self._send_ack, nid, rep["seq"])
        self.board_recent[nid] = (t, rep["level"])
        if self.pi_alive:
            self.process(rep, t, rssi)
        else:
            self._failsafe(t)

    def _send_ack(self, nid, seq):
        if self.board_alive:
            self.sim.channel.downlink(self.sim.nodes[nid], lora.dl_encode(C.NODE_KEYS[nid], lora.DL_ACK, nid, seq & 0xFF, 0))

    def _failsafe(self, t):
        """Board-only rule: >=2 distinct nodes reporting Vigilance+ with at least one Alert inside the window."""
        fresh = {n: lv for n, (tt, lv) in self.board_recent.items() if t - tt <= self.window and lv >= 1}
        if len(fresh) >= max(2, self.quorum) and max(fresh.values()) >= 2 and not self.siren:
            self.set_siren(True, "board fail-safe: Pi down, %d nodes corroborate" % len(fresh))
            self.beacon = "red"

    # =========================================================== RASPBERRY PI: decision engine
    def process(self, rep, t, rssi):
        sim = self.sim
        nid = rep["node"]
        offset = rep["ts"] - (C.START_CLOCK + t)
        if abs(offset) > C.STALE_LIMIT:
            self.rejected["stale"] += 1
            sim.log("GW", "warn", "Node %d report flagged stale/invalid (clock offset %.0f s)" % (nid, offset))
            return
        v = self.views.get(nid)
        was_silent = bool(v and v.get("silent"))
        prev_deg = bool(v and v.get("degraded"))
        self.views[nid] = {"t_rx": t, "level": rep["level"], "score": rep["score"], "mode": rep["mode"], "evidence": rep["evidence"],
                           "batt": rep["batt"], "degraded": rep["degraded"], "temp": rep["temp"], "pm25": rep["pm25"],
                           "co": rep["co"], "offset": round(offset, 1), "rssi": round(rssi), "silent": False, "seq": rep["seq"]}
        if was_silent:
            sim.log("GW", "ok", "Node %d is reporting again" % nid)
        if rep["degraded"] and not prev_deg:
            sim.log("GW", "warn", "Node %d reports a degraded sensor (excluded from its score)" % nid)
            self._event("sensor_degraded", {"node": nid})
        self._event("telemetry", {"node": nid, "level": rep["level"], "score": rep["score"], "mode": rep["mode"], "batt": rep["batt"],
                                  "temp": rep["temp"], "pm25": rep["pm25"], "co": rep["co"], "degraded": rep["degraded"],
                                  "rssi": round(rssi), "offset": round(offset, 1)})
        self.evaluate()

    def _active(self, t):
        out = {}
        for nid, v in self.views.items():
            if v["level"] >= 1 and t - v["t_rx"] <= self.window and (v["evidence"] & 7):
                out[nid] = v
        return out

    def _corroborated(self, active):
        """Distinct nodes connected (via neighbour links) to an Alert-level node."""
        seeds = [n for n, v in active.items() if v["level"] >= 2]
        seen, stack = set(seeds), list(seeds)
        while stack:
            n = stack.pop()
            for m in self.neighbours[n]:
                if m in active and m not in seen:
                    seen.add(m)
                    stack.append(m)
        return seen if seeds else set()

    def evaluate(self):
        sim, t = self.sim, self.sim.t
        active = self._active(t)
        alerts = [n for n, v in active.items() if v["level"] >= 2]
        inc = self.current
        if inc is None:
            if alerts and t >= self.suppress_until:
                inc = self._open_incident(min(alerts, key=lambda n: self.views[n]["t_rx"]))
            else:
                return
        if active:
            inc["last_active"] = t
        for n, v in active.items():
            inc["first_detect"].setdefault(n, v["t_rx"])
            inc["members"][n] = {"score": v["score"], "level": v["level"], "t": round(v["t_rx"], 1)}
        for n in alerts:                                   # neighbour-only wake-up (SET_MODE)
            for nb in self.neighbours[n]:
                v = self.views.get(nb)
                if v is None or v["mode"] < C.MODE_VIGILANCE:
                    self.request_mode(nb, C.MODE_VIGILANCE)
        if inc["state"] == "CANDIDATE":
            group = self._corroborated(active)
            if len(group) >= max(2, self.quorum):
                self._confirm(inc, "corroboration by %d nodes (%s)" % (len(group), ", ".join("N%d" % n for n in sorted(group))))
        if inc["state"] == "CONFIRMED":
            self._estimate(inc)
        inc["score"] = self._inc_score(inc)

    def _inc_score(self, inc):
        base = max([m["score"] for m in inc["members"].values()] or [0])
        return min(100, base + (C.PTS_NEIGHBOUR if inc["bonus"] else 0))   # +20 once per incident

    def _open_incident(self, origin):
        sim = self.sim
        self.inc_counter += 1
        inc = {"id": "INC-%03d" % self.inc_counter, "state": "CANDIDATE", "origin": origin, "t_open": sim.t,
               "clock_open": sim.clock_str(), "t_confirm": None, "confirm_source": None, "members": {},
               "first_detect": {}, "bonus": False, "score": 0, "centroid": None, "uncertainty_m": None,
               "direction": None, "silent": [], "last_active": sim.t, "notified": False, "village_eta_min": None}
        self.current = inc
        self.beacon = "amber"
        sim.log("GW", "warn", "%s opened: Node %d at ALERT level. Not confirmed: waiting for neighbours" % (inc["id"], origin))
        self._event("incident", self._inc_public(inc))
        if self.siren_on == "alert":
            self.set_siren(True, "Alert level (single node, setting 'siren at Alert')")
        return inc

    def _confirm(self, inc, source):
        sim = self.sim
        inc["state"] = "CONFIRMED"
        inc["t_confirm"] = sim.t
        inc["clock_confirm"] = sim.clock_str()
        inc["confirm_source"] = source
        if not inc["bonus"]:
            inc["bonus"] = True
        self.beacon = "red"
        sim.log("GW", "alert", "%s CONFIRMED: %s. Neighbour bonus +%d applied once" % (inc["id"], source, C.PTS_NEIGHBOUR))
        self._estimate(inc, force=True)
        inc["score"] = self._inc_score(inc)
        if self.siren_on in ("confirmed", "alert"):
            self.set_siren(True, "incident %s confirmed" % inc["id"])
        self._notify(inc)
        self._event("incident", self._inc_public(inc))

    # ------------------------------------------------------------------ localisation, direction, risk map
    def _estimate(self, inc, force=False):
        sim, t = self.sim, self.sim.t
        ids = [n for n in inc["members"]]
        if not ids:
            return
        ws = {n: max(1.0, float(inc["members"][n]["score"])) for n in ids}
        sw = sum(ws.values())
        cx = sum(ws[n] * C.NODE_LAYOUT[n][0] for n in ids) / sw
        cy = sum(ws[n] * C.NODE_LAYOUT[n][1] for n in ids) / sw
        unc = math.sqrt(sum(ws[n] * ((C.NODE_LAYOUT[n][0] - cx) ** 2 + (C.NODE_LAYOUT[n][1] - cy) ** 2) for n in ids) / sw)
        inc["centroid"] = {"x": round(cx, 1), "y": round(cy, 1), "latlon": to_latlon(cx, cy)}
        inc["uncertainty_m"] = round(unc)
        inc["reporting_nodes"] = sorted(ids)
        inc["direction"] = self._direction(inc)
        if force or t - self._last_risk_t >= 30.0:
            self._last_risk_t = t
            self.risk = self._spread_map(cx, cy)
            inc["village_eta_min"] = self.risk["village_eta_min"]

    def _direction(self, inc):
        fd = inc["first_detect"]
        pts = sorted([(tt, *C.NODE_LAYOUT[n][:2]) for n, tt in fd.items()])
        wx, wy = wind_to_vector(self._wind()[0])
        wind_b = bearing_deg(wx, wy)
        det_b = None
        conf = "none"
        if len(pts) >= 3:
            (t1, x1, y1), (t2, x2, y2), (t3, x3, y3) = pts[:3]
            dx2, dy2, dx3, dy3 = x2 - x1, y2 - y1, x3 - x1, y3 - y1
            det = dx2 * dy3 - dx3 * dy2
            if abs(det) > 1e-6 and max(t2 - t1, t3 - t1) >= 5.0:
                px = ((t2 - t1) * dy3 - (t3 - t1) * dy2) / det
                py = (dx2 * (t3 - t1) - dx3 * (t2 - t1)) / det
                if math.hypot(px, py) > 1e-9:
                    det_b = bearing_deg(px, py)
                    conf = "low"
        elif len(pts) == 2 and pts[1][0] - pts[0][0] >= 5.0:
            det_b = bearing_deg(pts[1][1] - pts[0][1], pts[1][2] - pts[0][2])
            conf = "low"
        if det_b is None:
            comb, agree = wind_b, None
        else:
            dx = 0.5 * math.sin(math.radians(det_b)) + 0.5 * wx
            dy = 0.5 * math.cos(math.radians(det_b)) + 0.5 * wy
            comb = bearing_deg(dx, dy) if math.hypot(dx, dy) > 0.05 else wind_b
            diff = abs((det_b - wind_b + 180) % 360 - 180)
            agree = diff <= 60
        return {"bearing": round(comb), "compass": compass(comb), "wind_bearing": round(wind_b),
                "detection_bearing": None if det_b is None else round(det_b),
                "consistent": agree, "confidence": conf if agree else ("conflicting" if agree is False else "wind only"),
                "label": "PROVISIONAL, not validated"}

    def _wind(self):
        """Latest weather-station reading (refreshed every tick)."""
        if self._weather is None:
            self._refresh_weather()
        return self._weather

    def _refresh_weather(self):
        w = self.sim.world.weather_station(self.sim.rng)
        self._weather = (w["wind_from"], w["wind_speed"], w["rh"])

    def _spread_map(self, ox, oy):
        """Exploratory spread model: minimum travel time over a cell grid (labelled exploratory, never a forecast)."""
        wf, u, rh = self._wind()
        wx, wy = wind_to_vector(wf)
        cell = C.CA_CELL
        nx, ny = int(C.WORLD_W / cell), int(C.WORLD_H / cell)
        rh_f = min(1.3, max(0.6, 1.5 - rh / 100.0))
        start = (min(nx - 1, max(0, int(ox / cell))), min(ny - 1, max(0, int(oy / cell))))
        eta = {start: 0.0}
        heap = [(0.0, start)]
        dirs = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
        while heap:
            d0, (cx, cy) = heapq.heappop(heap)
            if d0 > eta.get((cx, cy), 1e18):
                continue
            for dx, dy in dirs:
                qx, qy = cx + dx, cy + dy
                if not (0 <= qx < nx and 0 <= qy < ny):
                    continue
                step = math.hypot(dx, dy) * cell
                cos_t = (dx * wx + dy * wy) / math.hypot(dx, dy)
                ros = C.ROS_BASE * max(0.25, 1.0 + C.ROS_WIND_GAIN * u * cos_t) * rh_f
                nd = d0 + step / ros
                if nd < eta.get((qx, qy), 1e18):
                    eta[(qx, qy)] = nd
                    heapq.heappush(heap, (nd, (qx, qy)))
        vx, vy = int(C.VILLAGE_POS[0] / cell), int(C.VILLAGE_POS[1] / cell)
        v_eta = eta.get((vx, vy), 1e18) / 60.0
        cells = [[x, y, round(e / 60.0, 1)] for (x, y), e in eta.items() if e / 60.0 <= 120]
        return {"cell": cell, "nx": nx, "ny": ny, "cells": cells, "origin": [ox, oy], "t": round(self.sim.t, 0),
                "village_eta_min": round(v_eta) if v_eta < 1e6 else None, "label": "EXPLORATORY risk map, not a fire-spread forecast"}

    # ------------------------------------------------------------------ SET_MODE (neighbour-only wake-up)
    def request_mode(self, nid, mode):
        sim, t = self.sim, self.sim.t
        hist = [x for x in self.mode_cmds.get(nid, []) if t - x < 3600]
        if hist and t - hist[-1] < C.SET_MODE_MIN_GAP:
            return
        if len(hist) >= C.SET_MODE_MAX_PER_HOUR:
            sim.log("GW", "warn", "SET_MODE to node %d suppressed: hourly limit (battery protection)" % nid)
            return
        hist.append(t)
        self.mode_cmds[nid] = hist
        self.cmd_id = (self.cmd_id + 1) & 0xFF
        cid = self.cmd_id
        node = sim.nodes[nid]
        sim.set_mode_requested[(nid, cid)] = t
        slot = t + ((node.slot_phase - t) % C.RX_SLOT_PERIOD) + 0.02
        sim.log("GW", "info", "SET_MODE=%s queued for node %d: sent at its next receive window in %.0f s" % (C.MODE_NAMES[mode], nid, slot - t))
        sim.at(slot, self._tx_set_mode, nid, mode, cid)

    def _tx_set_mode(self, nid, mode, cid):
        if self.board_alive:
            self.sim.channel.downlink(self.sim.nodes[nid], lora.dl_encode(C.NODE_KEYS[nid], lora.DL_SET_MODE, nid, cid, mode))

    # ------------------------------------------------------------------ notifications
    def _messages(self, inc):
        d = inc["direction"] or {}
        cen = inc["centroid"] or {"x": 0, "y": 0, "latlon": (0, 0)}
        dist_v = int(math.hypot(cen["x"] - C.VILLAGE_POS[0], cen["y"] - C.VILLAGE_POS[1]))
        eta = inc.get("village_eta_min")
        eta_txt = "%s min" % eta if eta is not None else "n/d"
        dirtxt = "%s (%d°)" % (d.get("compass", "?"), d.get("bearing", 0))
        v = C.VILLAGE_NAME
        return {
            "household": {
                "fr": "ALERTE INCENDIE (provisoire) - %s : feu probable a ~%d m, propagation vers %s. Eloignez-vous de la lisiere, suivez la Protection civile. Sirene active." % (v, dist_v, dirtxt),
                "ar": "تنبيه حريق (مبدئي) - %s: حريق محتمل على بعد ~%d م، الاتجاه %s. ابتعدوا عن حافة الغابة واتبعوا تعليمات الحماية المدنية. الصفارة تعمل." % (v, dist_v, dirtxt)},
            "farmer": {
                "fr": "FEU detecte pres de vos parcelles. Zone menacee: direction %s. Arrivee estimee au village: %s (estimation exploratoire). Mettez betail et materiel a l'abri." % (dirtxt, eta_txt),
                "ar": "حريق قرب أراضيكم. المنطقة المهددة: الاتجاه %s. الوصول التقديري للقرية: %s (تقدير استكشافي). أبعدوا المواشي والمعدات." % (dirtxt, eta_txt)},
            "municipality": {
                "fr": "%s CONFIRME (noeuds: %s, score %d). Centre ~(%.5f, %.5f) +/-%d m. Direction provisoire %s. Mairie: informer les habitants, voir tableau de bord." % (
                    inc["id"], ",".join("N%d" % n for n in inc.get("reporting_nodes", [])), inc["score"], cen["latlon"][0], cen["latlon"][1], inc["uncertainty_m"] or 0, dirtxt),
                "ar": "%s مؤكد (العقد: %s). المركز التقريبي (%.5f, %.5f) ±%d م. الاتجاه المبدئي %s. على البلدية إعلام السكان." % (
                    inc["id"], ",".join("N%d" % n for n in inc.get("reporting_nodes", [])), cen["latlon"][0], cen["latlon"][1], inc["uncertainty_m"] or 0, dirtxt)},
            "civil_protection": {
                "fr": "%s PyroNet: CONFIRME par %s. Centre des noeuds (%.5f, %.5f), incertitude %d m. Vent %d° / %.1f m/s. Direction %s [NON VALIDEE]. ETA village %s. Decision operationnelle: Protection civile." % (
                    inc["id"], inc["confirm_source"], cen["latlon"][0], cen["latlon"][1], inc["uncertainty_m"] or 0,
                    self.sim.world.wind_from, self.sim.world.wind_speed, dirtxt, eta_txt),
                "ar": "%s: حريق مؤكد. مركز العقد (%.5f, %.5f) ±%d م. الريح %d° / %.1f م/ث. الاتجاه %s [غير مصادق عليه]. القرار العملياتي للحماية المدنية." % (
                    inc["id"], cen["latlon"][0], cen["latlon"][1], inc["uncertainty_m"] or 0, self.sim.world.wind_from,
                    self.sim.world.wind_speed, dirtxt)},
        }

    def _notify(self, inc):
        sim = self.sim
        inc["notified"] = True
        if not self.pi_alive:
            return
        for who, text in self._messages(inc).items():
            rec = {"id": uuid.uuid4().hex[:6], "t": sim.t, "clock": sim.clock_str(), "to": who, "fr": text["fr"], "ar": text["ar"],
                   "status": "queued", "incident": inc["id"], "retries": 0, "t_conf": inc["t_confirm"], "latency": None}
            self.outbox.append(rec)
            self.outbox = self.outbox[-24:]
            self._try_sms(rec)
        if sim.links["internet"]:
            sim.log("GW", "info", "Telegram message sent to the 4 recipient groups (Internet available)")
        else:
            sim.log("GW", "warn", "Telegram skipped: no Internet. SMS + siren only")

    def _try_sms(self, rec):
        sim = self.sim
        if not self.pi_alive:
            return
        if sim.links["cell"]:
            lat = sim.rng.uniform(*C.SMS_LATENCY)
            sim.after(lat, self._sms_done, rec)
        else:
            if rec["status"] == "queued":
                sim.log("GW", "warn", "SMS to %s not sent: no cellular coverage. Retrying every 30 s (siren active)" % rec["to"])
                sim.metrics["sms_failed"] += 1
            rec["status"] = "no coverage, retrying"
            rec["retries"] += 1
            if rec["retries"] < 40:
                sim.after(30.0, self._try_sms, rec)

    def _sms_done(self, rec):
        sim = self.sim
        if not sim.links["cell"]:
            self._try_sms(rec)
            return
        rec["status"] = "delivered"
        rec["latency"] = round(sim.t - rec["t_conf"], 1) if rec["t_conf"] is not None else None
        sim.metrics["sms_sent"] += 1
        sim.log("GW", "ok", "SMS delivered to %s (%.0f s after confirmation)" % (rec["to"], rec["latency"] or 0))
        self._event("sms", {"to": rec["to"], "incident": rec["incident"], "latency": rec["latency"]})

    # ------------------------------------------------------------------ periodic work
    def tick(self):
        sim, t = self.sim, self.sim.t
        sim.after(5.0, self.tick)
        self._refresh_weather()
        if not (self.board_alive and self.pi_alive):
            if self.siren and self.siren_since is not None and t - self.siren_since > 600:
                self.set_siren(False, "10 min siren limit")
            return
        inc = self.current
        if inc is not None:
            active = self._active(t)
            if active:
                inc["last_active"] = t
            idle = t - inc["last_active"]
            if inc["state"] == "CANDIDATE" and idle > min(C.INCIDENT_EXPIRE, self.window + 60):
                self._close(inc, "EXPIRED", "no corroboration: probable false alarm (not confirmed)")
            elif inc["state"] == "CONFIRMED" and idle > C.INCIDENT_CLEAR:
                inc["state"] = "CLEAR"
                self.beacon = "amber"
                sim.log("GW", "info", "%s: all nodes back to normal, awaiting operator closure" % inc["id"])
                self.set_siren(False, "nodes normal")
                self._event("incident", self._inc_public(inc))
        if self.siren and self.siren_since is not None and t - self.siren_since > 600:
            self.set_siren(False, "10 min siren limit, operator may re-arm")

    def _close(self, inc, state, why):
        sim = self.sim
        inc["state"] = state
        inc["t_close"] = sim.t
        sim.log("GW", "info" if state != "FALSE_ALARM" else "warn", "%s -> %s (%s)" % (inc["id"], state, why))
        if self.current is inc:
            self.current = None
            self.closed.append(self._inc_public(inc))
            self.closed = self.closed[-5:]
        self.beacon = None
        if state in ("EXPIRED", "FALSE_ALARM", "CLOSED"):
            self.set_siren(False, state.lower())
            self.suppress_until = sim.t + (120.0 if state == "EXPIRED" else 300.0)
        self._event("incident", self._inc_public(inc))

    def silent_check(self):
        sim, t = self.sim, self.sim.t
        sim.after(30.0, self.silent_check)
        if not (self.board_alive and self.pi_alive):
            return
        for nid in sim.nodes:
            v = self.views.get(nid)
            if v is None or v["silent"]:
                continue
            per = {0: C.NORMAL_HEARTBEAT, 1: 60.0, 2: 30.0}[v["mode"]]
            if t - v["t_rx"] > C.SILENT_FACTOR * per:
                v["silent"] = True
                nb_alert = [n for n in self.neighbours[nid] if self.views.get(n, {}).get("level", 0) >= 1]
                sim.log("GW", "err", "SILENT NODE %d (no report for %.0f s)%s" % (nid, t - v["t_rx"],
                        ". Neighbours are in alert: RISK RAISED (node may be destroyed)" if nb_alert or self.current else ""))
                self._event("silent_node", {"node": nid, "neighbours_alert": nb_alert})
                if self.current is not None and nid not in self.current["silent"]:
                    self.current["silent"].append(nid)

    # ------------------------------------------------------------------ operator
    def operator_action(self, action, incident=None, origin="gateway console", remote=False):
        sim = self.sim
        inc = self.current
        if inc is None or (incident and inc["id"] != incident):
            return {"ok": False, "error": "no matching active incident at the gateway"}
        if not self.pi_alive:
            return {"ok": False, "error": "Raspberry Pi down"}
        sim.log("GW", "info", "Operator (%s): %s on %s" % (origin, action, inc["id"]))
        if action == "confirm":
            if inc["state"] == "CANDIDATE":
                self._confirm(inc, "human operator (%s)" % origin)
            self._event("operator", {"incident": inc["id"], "action": "confirm", "label": "fire", "origin": origin})
        elif action == "false_alarm":
            self._event("operator", {"incident": inc["id"], "action": "false_alarm", "label": "false_alarm", "origin": origin,
                                     "members": {str(k): v for k, v in inc["members"].items()}})
            self._close(inc, "FALSE_ALARM", "operator marked false alarm")
        elif action == "close":
            self._event("operator", {"incident": inc["id"], "action": "close", "origin": origin})
            self._close(inc, "CLOSED", "operator closed")
        elif action == "silence":
            self.set_siren(False, "operator silence")
            self._event("operator", {"incident": inc["id"], "action": "silence", "origin": origin})
        else:
            return {"ok": False, "error": "unknown action"}
        return {}

    # ------------------------------------------------------------------ queue + deferred synchronisation
    def _event(self, typ, payload):
        sim = self.sim
        ev = {"id": uuid.uuid4().hex[:12], "type": typ, "t": round(sim.t, 1), "clock": sim.clock_str(), "payload": payload}
        self.queue.append(ev)
        if len(self.queue) > 3000:
            self.queue = [e for e in self.queue if e["type"] != "telemetry"][-3000:]
        return ev

    def sync_tick(self):
        sim, t = self.sim, self.sim.t
        sim.after(C.SYNC_PERIOD, self.sync_tick)
        if not (self.pi_alive and sim.links["internet"]):
            return
        for k in [k for k, ts in self.inflight.items() if t - ts > 12.0]:
            del self.inflight[k]
        batch = [e for e in self.queue if e["id"] not in self.inflight][:60]
        for e in batch:
            self.inflight[e["id"]] = t
            sim.after(C.LATENCY_INTERNET, self._deliver, e)
        for cmd in sim.central.take_commands():
            self.operator_action(cmd["action"], cmd["incident"], origin="central platform", remote=True)

    def _deliver(self, ev):
        sim = self.sim
        if not sim.links["internet"]:
            self.inflight.pop(ev["id"], None)
            return
        sim.central.ingest(ev)
        sim.metrics["sync_events"] += 1
        if sim.rng.random() >= C.ACK_LOSS_PROB:
            sim.after(C.LATENCY_INTERNET, self._ack, ev["id"])

    def _ack(self, evid):
        self.queue = [e for e in self.queue if e["id"] != evid]
        self.inflight.pop(evid, None)

    # ------------------------------------------------------------------ UI
    def _inc_public(self, inc):
        out = {k: v for k, v in inc.items() if k not in ("first_detect",)}
        out["first_detect"] = {str(k): round(v, 1) for k, v in inc["first_detect"].items()}
        out["members"] = {str(k): v for k, v in inc["members"].items()}
        out["siren"] = self.siren
        return out

    def snapshot(self):
        sim = self.sim
        t = sim.t
        views = {}
        for nid, v in self.views.items():
            views[str(nid)] = dict(v, age=round(t - v["t_rx"], 1))
        return {
            "board_alive": self.board_alive, "pi_alive": self.pi_alive, "siren": self.siren, "siren_reason": self.siren_reason,
            "beacon": self.beacon, "views": views, "incident": None if self.current is None else self._inc_public(self.current),
            "closed": self.closed, "queue": len(self.queue), "inflight": len(self.inflight),
            "outbox": [{k: v for k, v in r.items() if k != "t_conf"} for r in self.outbox[-8:]],
            "params": {"quorum": self.quorum, "window": self.window, "siren_on": self.siren_on},
            "rejected": dict(self.rejected), "neighbours": {str(k): v for k, v in self.neighbours.items()},
            "risk": self.risk if (self.current and self.current["state"] == "CONFIRMED") else None,
        }
