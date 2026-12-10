"""Networked mode: one centre and three node agents talking over real HTTP on localhost
(the same code path as four PCs on a LAN). Takes about 15 seconds."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from nexus import server                 # noqa: E402
from nexus.agent import Agent            # noqa: E402
from nexus.engine import Sim             # noqa: E402


class TestFourProcessMode(unittest.TestCase):
    def test_wildfire_over_the_network(self):
        sim = Sim(seed=7, remote=[1, 2, 3])
        srv = server.serve(sim, "127.0.0.1", 0, token="t")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        agents = [Agent(i, "127.0.0.1:%d" % port, token="t") for i in (1, 2, 3)]
        for a in agents:
            a.start_background()
        try:
            deadline = time.time() + 10
            while time.time() < deadline and not all(n.connected for n in sim.nodes.values()):
                time.sleep(0.2)
            self.assertTrue(all(n.connected for n in sim.nodes.values()), "agents did not connect")
            sim.control("speed", value=30)
            sim.control("scenario", name="wildfire")
            deadline = time.time() + 40
            while time.time() < deadline:
                inc = sim.gateway.current
                if inc and inc["state"] == "CONFIRMED" and sim.metrics["sms_sent"] >= 4:
                    break
                time.sleep(0.3)
            inc = sim.gateway.current
            self.assertIsNotNone(inc)
            self.assertEqual(inc["state"], "CONFIRMED")
            self.assertTrue(sim.gateway.siren)
            self.assertGreaterEqual(sim.metrics["sms_sent"], 4)
        finally:
            srv.shutdown()

    def test_wrong_token_rejected(self):
        sim = Sim(seed=7, remote=[1])
        srv = server.serve(sim, "127.0.0.1", 0, token="right")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        a = Agent(1, "127.0.0.1:%d" % srv.server_address[1], token="wrong")
        a.start_background()
        try:
            time.sleep(1.5)
            self.assertFalse(sim.nodes[1].connected)
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
