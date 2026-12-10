"""Centre-side stand-in for a node that runs on another PC (see agent.py).
It looks like a Node to the gateway, the radio channel and the dashboard, but its state is
whatever the remote agent last reported, and its downlinks are queued for the agent to fetch."""
import time
from collections import deque

from . import config as C


class RemoteNode:
    remote = True

    def __init__(self, sim, nid, x, y, clock_offset):
        self.sim, self.id, self.x, self.y, self.clock_offset = sim, nid, x, y, clock_offset
        self.slot_phase = (nid * 7) % int(C.RX_SLOT_PERIOD)
        self.rx_open_until = -1.0
        self.mailbox = []                # downlinks waiting for the agent
        self.cmds = []                   # kill / revive / fault commands waiting for the agent
        self.host = None
        self.last_seen = None
        self.alive = True
        self.mode = self.level = self.score = self.evidence = 0
        self.batt_pct, self.mah = 100.0, C.BATT_CAPACITY_MAH
        self._autonomy = None
        self.degraded, self.faults = set(), set()
        self.low_batt = False
        self.last = {}
        self.tx_count, self.duty_pct, self.seq = 0, 0.0, 0
        self.chart = deque(maxlen=90)

    @property
    def connected(self):
        return self.last_seen is not None and time.monotonic() - self.last_seen < 3.0

    def start(self):
        pass

    def apply(self, st, host):
        self.host = host
        self.last_seen = time.monotonic()
        self.alive, self.mode, self.level, self.score = st["alive"], st["mode"], st["level"], st["score"]
        self.evidence, self.batt_pct, self.mah = st["evidence"], st["batt"], st["mah"]
        self._autonomy = st["autonomy"]
        self.degraded, self.faults, self.low_batt = set(st["degraded"]), set(st["faults"]), st["low_batt"]
        self.last, self.tx_count, self.duty_pct, self.seq = st["last"], st["tx"], st["duty"], st["seq"]
        self.chart = deque((tuple(c) for c in st["chart"]), maxlen=90)

    def autonomy_days(self):
        return self._autonomy

    def kill(self, reason=""):
        self.cmds.append({"type": "kill"})

    def revive(self):
        self.cmds.append({"type": "revive"})

    def set_fault(self, fault, on):
        self.cmds.append({"type": "fault", "fault": fault, "on": bool(on)})

    def take_cmds(self):
        c, self.cmds = self.cmds, []
        return c

    def take_mailbox(self):
        m, self.mailbox = self.mailbox, []
        return m
