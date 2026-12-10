"""Field node: ESP32 + SHT31 + SPS30 + CO cell + flame module (report 4.2, 5.1-5.4).
Answers one question only: "is what I measure abnormal?"  It never declares a confirmed fire."""
import math
from collections import deque

from . import config as C
from . import lora


class Node:
    SAT = {"temp": 85.0, "pm25": 1000.0, "co": 1000.0}

    def __init__(self, sim, nid, x, y, clock_offset):
        self.sim, self.id, self.x, self.y = sim, nid, x, y
        self.clock_offset = clock_offset
        self.key = C.NODE_KEYS[nid]
        self.alive = True
        self.seq = 0
        # sensors / processing
        self.faults = set()                  # 'co_fail','co_stuck','pm_fail','temp_fail'
        self._stuck = {}
        self.raw_hist = {k: deque(maxlen=8) for k in ("temp", "pm25", "co")}
        self.filt_hist = deque(maxlen=40)    # (t, T, pm, co) filtered
        self.baseline = None
        self._init_samples = []
        self.degraded = set()
        self._prev_deg = False
        # decision state
        self.score = 0
        self.level = 0
        self.evidence = 0
        self.mode = C.MODE_NORMAL
        self.forced_mode = C.MODE_NORMAL
        self.forced_until = 0.0
        self.calm = 0
        self.last = {}                       # last readings for the UI
        # radio
        self.last_tx = -1e9
        self.tx_log = deque()                # (t, airtime)
        self.tx_count = 0
        self.tx_dropped_duty = 0
        self.rx_open_until = -1.0
        self.pending_ack = {}                # seq -> retries left
        self.mode_changes = []               # (t, from, to, reason) for the UI
        # energy
        self.mah = C.BATT_CAPACITY_MAH
        self.consumed_total = 0.0
        self.cons_hist = deque(maxlen=400)
        self._last_batt_t = 0.0
        self.low_batt = False
        # history for charts
        self.chart = deque(maxlen=160)       # (t, score, T, pm25, co)
        self._wake_handle = None
        self.slot_phase = (nid * 7) % int(C.RX_SLOT_PERIOD)

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        self._last_batt_t = self.sim.t
        self.sim.after(self.sim.rng.uniform(1, 8) + self.id, self.wake)
        first_slot = self.sim.t + ((self.slot_phase - self.sim.t) % C.RX_SLOT_PERIOD)
        self.sim.at(first_slot, self.rx_slot)

    def kill(self, reason="power/physical loss"):
        if self.alive:
            self.alive = False
            self.sim.log("NODE%d" % self.id, "err", "Node %d is down (%s)" % (self.id, reason))

    def revive(self):
        if not self.alive:
            self.alive = True
            self._last_batt_t = self.sim.t
            self.mah = max(self.mah, 0.3 * C.BATT_CAPACITY_MAH)
            self.sim.log("NODE%d" % self.id, "ok", "Spare node swapped in for Node %d (community repair level 1)" % self.id)
            self.sim.after(1.0, self.wake)
            first_slot = self.sim.t + ((self.slot_phase - self.sim.t) % C.RX_SLOT_PERIOD)
            self.sim.at(first_slot, self.rx_slot)

    # ------------------------------------------------------------------ energy
    def _batt_update(self):
        t = self.sim.t
        dt = t - self._last_batt_t
        if dt <= 0:
            return
        steps = max(1, int(dt // 300))
        h = dt / steps
        for k in range(steps):
            tm = self._last_batt_t + (k + 0.5) * h
            sun = self.sim.world.solar_factor(C.START_CLOCK + tm)
            harvest_ma = C.SOLAR_PANEL_W * C.SOLAR_EFFICIENCY / C.BATT_VOLTAGE * 1000.0 * sun
            sleep_mah = C.I_SLEEP_MA * h / 3600.0
            self.mah += harvest_ma * h / 3600.0 - sleep_mah
            self.consumed_total += sleep_mah
        self.mah = min(self.mah, C.BATT_CAPACITY_MAH)
        self._last_batt_t = t

    def _spend(self, mah):
        self.mah -= mah
        self.consumed_total += mah

    @property
    def batt_pct(self):
        return max(0.0, 100.0 * self.mah / C.BATT_CAPACITY_MAH)

    def autonomy_days(self):
        """Projected days of operation with no sun at the recent consumption rate."""
        if len(self.cons_hist) < 2:
            return None
        t0, c0 = self.cons_hist[0]
        t1, c1 = self.cons_hist[-1]
        if t1 - t0 < 120:
            return None
        rate_per_day = (c1 - c0) / (t1 - t0) * 86400.0
        return max(0.0, self.mah) / rate_per_day if rate_per_day > 0 else None

    # ------------------------------------------------------------------ sensing + processing
    def _read(self):
        s = self.sim
        r = s.world.sense(self.id, self.x, self.y, s.t, C.START_CLOCK + s.t, s.rng)
        out = {"temp": r["temp"], "rh": r["rh"], "pm25": r["pm25"], "co": r["co"], "flame": r["flame"]}
        for key, fault_pm in (("co", "co"), ("pm25", "pm"), ("temp", "temp")):
            if fault_pm + "_fail" in self.faults:
                out[key] = None
            elif fault_pm + "_stuck" in self.faults:
                self._stuck.setdefault(key, out[key] if out[key] is not None else 0.0)
                out[key] = self._stuck[key]
            else:
                self._stuck.pop(key, None)
        return out

    @staticmethod
    def _in_range(k, v):
        return v is not None and v == v and v >= (-40 if k == "temp" else 0.0)

    def _process(self, raw):
        """Validation, cleaning, feature extraction, score (5.1, 5.2)."""
        t = self.sim.t
        valid = {}
        self.degraded = set()
        for k in ("temp", "pm25", "co"):
            v = raw[k]
            if not self._in_range(k, v):          # range check + failed read
                self.degraded.add(k)
                continue
            v = min(v, self.SAT[k])                              # sensor saturates at its physical maximum
            self.raw_hist[k].append(v)
            h = self.raw_hist[k]
            if len(h) == h.maxlen and max(h) - min(h) < 1e-9 and v < 0.98 * self.SAT[k]:   # stuck-value check
                self.degraded.add(k)
                continue
            last3 = sorted(list(h)[-3:])
            valid[k] = last3[len(last3) // 2]                   # median filter
        # baseline: assumed clean at installation, then slowly tracked when calm
        if self.baseline is None:
            self._init_samples.append(dict(valid))
            if len(self._init_samples) >= 1:               # calibrated against clean air at installation
                self.baseline = {k: sum(s[k] for s in self._init_samples if k in s) / max(1, sum(1 for s in self._init_samples if k in s))
                                 for k in ("temp", "pm25", "co")}
            base = {k: valid.get(k, 0) for k in ("temp", "pm25", "co")}
        else:
            base = self.baseline
        dev = {k: (valid[k] - base[k]) if k in valid else None for k in ("temp", "pm25", "co")}
        # features
        rate30 = 0.0
        d120 = 0.0
        if "temp" in valid:
            hist = [h for h in self.filt_hist if h[1] is not None]
            old = [h for h in hist if t - h[0] >= 28]
            ref = old[-1] if old else (hist[-1] if hist else None)
            if ref and t - ref[0] > 1:
                rate30 = (valid["temp"] - ref[1]) / (t - ref[0]) * 30.0
            old2 = [h for h in hist if t - h[0] >= 115]
            if old2:
                d120 = valid["temp"] - old2[-1][1]
        self.filt_hist.append((t, valid.get("temp"), valid.get("pm25"), valid.get("co")))
        # rule-based score (provisional weights, failed sensor contributes nothing)
        ev = 0
        score = 0
        if dev["temp"] is not None and dev["temp"] >= C.TH_TEMP_DELTA:
            score += C.PTS_TEMP
            ev |= lora.EV_TEMP
        if dev["pm25"] is not None and dev["pm25"] >= C.TH_PM25_DELTA:
            score += C.PTS_SMOKE
            ev |= lora.EV_SMOKE
        if dev["co"] is not None and dev["co"] >= C.TH_CO_DELTA:
            score += C.PTS_CO
            ev |= lora.EV_CO
        if "temp" in valid and (rate30 >= C.TH_RISE_30S or d120 >= 6.0):
            score += C.PTS_RISE
            ev |= lora.EV_RISE
        if raw["flame"] and score >= C.LVL_VIGILANCE:       # confirming input only
            score += C.FLAME_BONUS
            ev |= lora.EV_FLAME
        score = min(C.NODE_SCORE_CAP, score)
        level = 2 if score >= C.LVL_ALERT else (1 if score >= C.LVL_VIGILANCE else 0)
        if self.baseline is not None and level == 0 and score < C.LVL_VIGILANCE:
            for k in ("temp", "pm25", "co"):
                if k in valid:
                    self.baseline[k] += 0.05 * (valid[k] - self.baseline[k])
        self.last = {"temp": raw["temp"], "rh": raw["rh"], "pm25": raw["pm25"], "co": raw["co"],
                     "flame": raw["flame"], "dtemp": dev["temp"], "dpm": dev["pm25"], "dco": dev["co"], "rate30": rate30}
        return score, level, ev

    # ------------------------------------------------------------------ main cycle
    def wake(self):
        sim = self.sim
        if not self.alive or self.mah <= 0:
            if self.alive:
                self.kill("battery empty")
            return
        self._batt_update()
        self.low_batt = self.batt_pct < C.LOW_BATT_PCT
        raw = self._read()
        score, level, ev = self._process(raw)
        prev_level, prev_mode = self.level, self.mode
        self.score, self.level, self.evidence = score, level, ev
        self.chart.append((sim.t, score, raw["temp"], raw["pm25"], raw["co"]))

        # mode logic (5.3)
        own = C.MODE_FIRE if level == 2 else (C.MODE_VIGILANCE if level == 1 else C.MODE_NORMAL)
        forced = self.forced_mode if sim.t < self.forced_until else C.MODE_NORMAL
        if own >= self.mode:
            self.calm = 0
            new_mode = max(own, forced)
        else:
            self.calm += 1
            new_mode = max(own, forced) if (self.calm >= 3 or forced > own) else self.mode
        new_mode = max(new_mode, forced)
        if new_mode != self.mode:
            self.mode_changes.append((sim.t, self.mode, new_mode))
            self.sim.log("NODE%d" % self.id, "info" if new_mode < prev_mode else "warn",
                         "Node %d mode %s -> %s (score %d)" % (self.id, C.MODE_NAMES[self.mode], C.MODE_NAMES[new_mode], score))
            self.mode = new_mode

        period = {C.MODE_NORMAL: C.NORMAL_PERIOD, C.MODE_VIGILANCE: C.VIGILANCE_PERIOD, C.MODE_FIRE: C.FIRE_PERIOD}[self.mode]
        if self.low_batt and self.mode == C.MODE_NORMAL:
            period *= 3                                   # low-battery mode (6.2)
        active_s = min(C.ACTIVE_CYCLE_S, period)
        self._spend(C.I_ACTIVE_MA * active_s / 3600.0)
        self.cons_hist.append((sim.t, self.consumed_total))

        # transmit decision (5.3, 4.4)
        escalated = level > prev_level
        alert_flag = escalated and level >= 2
        due = (sim.t - self.last_tx) >= C.NORMAL_HEARTBEAT - 1
        send = escalated or (level == 0 and prev_level > 0) or self.mode != C.MODE_NORMAL or due or new_mode != prev_mode or (bool(self.degraded) != self._prev_deg)
        self._prev_deg = bool(self.degraded)
        if send:
            jitter = sim.rng.uniform(0.02, 0.4) if alert_flag else sim.rng.uniform(0.05, 2.0)   # random jitter vs collisions
            sim.after(jitter, self.transmit, alert_flag)
        self._wake_handle = sim.after(period, self.wake)

    def transmit(self, alert=False, retries_left=C.ALERT_RETRIES, seq=None):
        sim = self.sim
        new = seq is None
        if new:
            self.seq = (self.seq + 1) & 0xFFFF
            seq = self.seq
        L = self.last
        node_ts = C.START_CLOCK + sim.t + self.clock_offset
        raw = lora.encode(self.key, self.id, seq, node_ts, L.get("temp", 0), L.get("rh", 0), L.get("pm25", 0),
                          L.get("co", 0), self.score, self.level, self.mode, bool(self.degraded), alert,
                          self.evidence, self.batt_pct)
        if not self._duty_ok(lora.airtime(len(raw))):
            self.tx_dropped_duty += 1
            sim.metrics["duty_blocked"] += 1
            sim.log("RADIO", "warn", "Node %d TX deferred: duty-cycle budget" % self.id)
            return
        at = sim.channel.uplink(self, raw)
        self.last_tx = sim.t
        self.tx_count += 1
        if alert:
            self.pending_ack[seq] = retries_left
            self.rx_open_until = sim.t + at + 1.0 + 0.4          # RX1 window for the ACK
            sim.after(at + C.ACK_TIMEOUT + sim.rng.uniform(0, 1.5), self._ack_timeout, seq, retries_left)

    def _ack_timeout(self, seq, retries_left):
        if seq not in self.pending_ack or not self.alive:
            return
        if retries_left <= 0:
            self.pending_ack.pop(seq, None)
            self.sim.log("NODE%d" % self.id, "err", "Node %d alert seq %d: no ACK after %d retries" % (self.id, seq, C.ALERT_RETRIES))
            return
        self.sim.metrics["retransmissions"] += 1
        self.sim.log("NODE%d" % self.id, "warn", "Node %d retransmits alert seq %d (%d left)" % (self.id, seq, retries_left - 1))
        self.pending_ack[seq] = retries_left - 1
        self.transmit(alert=True, retries_left=retries_left - 1, seq=seq)

    def _duty_ok(self, at):
        t = self.sim.t
        while self.tx_log and t - self.tx_log[0][0] > C.DUTY_WINDOW:
            self.tx_log.popleft()
        used = sum(a for _, a in self.tx_log)
        if used + at > C.DUTY_CYCLE_LIMIT * C.DUTY_WINDOW:
            return False
        self.tx_log.append((t, at))
        self._spend(C.I_TX_MA * at / 3600.0)
        return True

    @property
    def duty_pct(self):
        t = self.sim.t
        used = sum(a for tt, a in self.tx_log if t - tt <= C.DUTY_WINDOW)
        return 100.0 * used / min(C.DUTY_WINDOW, max(t, 60.0))

    # ------------------------------------------------------------------ receive windows
    def rx_slot(self):
        if not self.alive:
            return
        self.rx_open_until = max(self.rx_open_until, self.sim.t + 0.25)
        self._spend(C.I_RX_MA * 0.25 / 3600.0)
        self.sim.after(C.RX_SLOT_PERIOD, self.rx_slot)

    def on_downlink(self, raw):
        if not self.alive:
            return
        msg = lora.dl_decode(raw, self.key)
        if msg is None or msg["node"] != self.id:
            return
        if msg["type"] == lora.DL_ACK:
            for sq in [q for q in self.pending_ack if (q & 0xFF) == msg["cmd_id"]]:
                self.pending_ack.pop(sq, None)
                self.sim.log("NODE%d" % self.id, "info", "Node %d: alert seq %d acknowledged" % (self.id, sq))
        elif msg["type"] == lora.DL_SET_MODE:
            self.forced_mode = msg["arg"]
            self.forced_until = self.sim.t + C.VIGILANCE_HOLD
            self.sim.note_set_mode_applied(self.id, msg["cmd_id"], msg["arg"])
            if self.mode < msg["arg"]:
                self.mode_changes.append((self.sim.t, self.mode, msg["arg"]))
                self.mode = msg["arg"]
                self.calm = 0
                if self._wake_handle is not None:          # new rate takes effect at the next wake-up
                    self._wake_handle.cancelled = True
                    self._wake_handle = self.sim.after(1.0 + self.sim.rng.uniform(0, 1.5), self.wake)

    # ------------------------------------------------------------------ helpers shared with the networked mode
    def set_fault(self, fault, on):
        (self.faults.add if on else self.faults.discard)(fault)

    def export_status(self):
        """Everything the central dashboard needs to show about this node (sent by a remote node agent)."""
        ad = self.autonomy_days()
        return {
            "alive": self.alive, "mode": self.mode, "level": self.level, "score": self.score, "evidence": self.evidence,
            "batt": self.batt_pct, "mah": self.mah, "autonomy": ad, "degraded": sorted(self.degraded),
            "faults": sorted(self.faults), "low_batt": self.low_batt, "last": dict(self.last), "tx": self.tx_count,
            "duty": self.duty_pct, "seq": self.seq, "chart": [list(c) for c in list(self.chart)[-90:]],
        }
