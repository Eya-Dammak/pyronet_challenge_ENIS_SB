"""Behavioural tests: each one checks a claim made in the PyroNet Adaptive report.
Run:  python -m unittest discover -s tests -v"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nexus import config as C           # noqa: E402
from nexus import lora                  # noqa: E402
from nexus.engine import Sim            # noqa: E402


def fire_sim(**kw):
    s = Sim(seed=kw.get("seed", 7))
    s.run_until(30)
    s.control("ignite", x=380, y=330)
    return s


class TestRadio(unittest.TestCase):
    def test_airtime_close_to_report_estimate(self):
        # report 4.4: ~60 ms at SF7 and ~210 ms at SF9 for a ~20 byte packet
        self.assertAlmostEqual(lora.airtime(20, 7), 0.060, delta=0.015)
        self.assertAlmostEqual(lora.airtime(20, 9), 0.21, delta=0.06)

    def test_packet_size_and_auth(self):
        self.assertLessEqual(lora.PAYLOAD_LEN, 20)       # 12-20 bytes payload (4.4)
        raw = lora.encode(C.NODE_KEYS[1], 1, 5, 52000, 33.1, 40, 12.0, 0.5, 20, 0, 0, False, False, 0, 99)
        rep, err = lora.decode(raw, C.NODE_KEYS)
        self.assertIsNone(err)
        self.assertEqual(rep["node"], 1)
        bad = bytearray(raw)
        bad[14] = 79
        self.assertEqual(lora.decode(bytes(bad), C.NODE_KEYS)[1], "bad MAC")


class TestConfirmation(unittest.TestCase):
    def test_isolated_node_never_confirmed(self):
        s = Sim(seed=7)
        s.control("scenario", name="false_alarm")
        s.run_until(900)
        states = [i["state"] for i in s.gateway.closed]
        self.assertNotIn("CONFIRMED", states)
        self.assertFalse(s.gateway.siren)
        self.assertEqual(s.metrics["sms_sent"], 0)
        self.assertEqual(s.gateway.closed[-1]["state"], "EXPIRED")

    def test_node_score_capped_below_confirmed(self):
        s = fire_sim()
        s.run_until(400)
        for n in s.nodes.values():
            self.assertLessEqual(n.score, C.NODE_SCORE_CAP)
            self.assertLess(n.level, 3)

    def test_fire_confirmed_within_5_minutes(self):
        s = fire_sim()
        s.run_until(30 + 300)
        inc = s.gateway.current
        self.assertIsNotNone(inc)
        self.assertEqual(inc["state"], "CONFIRMED")
        self.assertLessEqual(inc["t_confirm"] - 30, 300)       # KPI 1.3: alert within 5 minutes
        self.assertTrue(s.gateway.siren)

    def test_neighbour_bonus_applied_once(self):
        s = fire_sim()
        s.run_until(600)
        inc = s.gateway.current
        self.assertTrue(inc["bonus"])
        self.assertLessEqual(inc["score"], max(m["score"] for m in inc["members"].values()) + C.PTS_NEIGHBOUR)
        self.assertLessEqual(inc["score"], 100)

    def test_quorum_cannot_drop_below_two(self):
        s = Sim()
        s.control("param", name="quorum", value=1)
        self.assertEqual(s.gateway.quorum, 2)

    def test_localisation_and_provisional_direction(self):
        s = fire_sim()
        s.run_until(400)
        inc = s.gateway.current
        self.assertIsNotNone(inc["centroid"])
        self.assertIn("PROVISIONAL", inc["direction"]["label"])
        self.assertIn("EXPLORATORY", s.gateway.risk["label"])

    def test_set_mode_latency_bounded_by_receive_window(self):
        s = fire_sim()
        s.run_until(600)
        lat = s.metrics["set_mode_latency"]
        self.assertTrue(lat)
        self.assertLessEqual(max(lat), C.RX_SLOT_PERIOD + 1)     # 5.3: worst case = one receive-window period


class TestResilience(unittest.TestCase):
    def test_offline_siren_sms_retry_and_dedup_sync(self):
        s = Sim(seed=7)
        s.control("scenario", name="offline")
        s.run_until(430)                     # fire confirmed, still offline, cell back at 420
        self.assertTrue(s.gateway.siren or s.gateway.current is not None)
        self.assertEqual(s.central.events_total, 0)             # nothing reached the platform while offline
        self.assertGreater(len(s.gateway.queue), 10)             # events wait in the local queue
        s.run_until(900)
        self.assertEqual(s.metrics["sms_sent"], 4)               # SMS retried after coverage returned
        self.assertLess(len(s.gateway.queue), 5)                 # queue flushed after the Internet returned
        self.assertTrue(any(i["auto"]["state"] == "CONFIRMED" or i["auto"]["state"] == "CLEAR" for i in s.central.incidents.values()))
        ids = [a for a in s.central.seen]
        self.assertEqual(len(ids), len(set(ids)))                # central stored each event id once

    def test_pi_down_failsafe_siren(self):
        s = Sim(seed=7)
        s.run_until(30)
        s.control("link", which="pi", up=False)
        s.control("ignite", x=380, y=330)
        s.run_until(600)
        self.assertTrue(s.gateway.siren, "board fail-safe must sound the siren without the Pi")
        self.assertIn("fail-safe", s.gateway.siren_reason)

    def test_forged_and_replayed_frames_rejected(self):
        s = Sim(seed=7)
        s.control("scenario", name="security")
        s.run_until(500)
        self.assertGreaterEqual(s.gateway.rejected["bad MAC"], 1)
        self.assertGreaterEqual(s.gateway.rejected["replay"], 1)
        self.assertIsNone(s.gateway.current)
        self.assertEqual(s.gateway.closed, [])

    def test_silent_node_raises_risk(self):
        s = Sim(seed=7)
        s.control("scenario", name="node_loss")
        s.run_until(700)
        self.assertTrue(any("SILENT NODE 2" in e["text"] for e in s.logbuf))
        self.assertTrue(any("RISK RAISED" in e["text"] for e in s.logbuf))

    def test_failed_sensor_does_not_look_normal(self):
        s = Sim(seed=7)
        s.run_until(30)
        s.control("node_fault", node=1, fault="co_fail", on=True)
        s.run_until(200)
        self.assertIn("co", s.nodes[1].degraded)
        self.assertTrue(any("degraded sensor" in e["text"] for e in s.logbuf))


class TestEnergyAndRadioBudget(unittest.TestCase):
    def test_normal_mode_consumption_matches_report(self):
        # report 4.5: ~600 mAh/day at one reading per minute
        s = Sim(seed=7)
        s.speed = 1
        s.run_until(86400)
        n = s.nodes[1]
        per_day = n.consumed_total
        self.assertTrue(450 <= per_day <= 750, per_day)

    def test_fire_mode_duty_cycle_below_one_percent(self):
        s = fire_sim()
        s.run_until(900)
        for n in s.nodes.values():
            self.assertLess(n.duty_pct, 1.0)
        self.assertEqual(s.metrics["duty_blocked"], 0)


if __name__ == "__main__":
    unittest.main()
