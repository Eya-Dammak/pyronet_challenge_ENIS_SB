# Architecture

```
 world.py (ground truth: wind, fires, barbecue/sun/dust)
      | sensors
      v
 node.py x3  --LoRa 868 MHz (engine.Channel: airtime, fading, collisions)-->  gateway.py
 (ESP32)     <--SET_MODE / ACK at fixed receive windows----------------------  board  +  Raspberry Pi
                                                                                 |  events (uuid), local queue
                                                                                 v  only when Internet is up
                                                                              central.py (dedup, incidents, audit)
```

- `engine.py`: discrete-event kernel (a heap of timed events), so airtime of 60 ms is simulated exactly even at
  300× speed. `Sim.control()` is the single entry point used by the dashboard buttons and the scenarios.
- `server.py`: serves `web/` and two endpoints: `GET /api/state` (full snapshot) and `POST /api/control`.
- Everything is deterministic for a given seed (`python run.py --seed 3`).

## Decision flow at the gateway

1. Board: decode, verify HMAC, check sequence (duplicate ignored, older sequence = replay rejected), ACK alerts.
2. Pi: compare node timestamp with gateway time (flag stale), update the node view.
3. A node at Alert (score 60 to 79) opens a candidate incident and wakes its neighbours (SET_MODE, rate-limited).
4. Confirmed when enough distinct nodes, connected through neighbour links to an Alert node, show compatible
   evidence (temperature, smoke or CO) inside the window; or when an operator confirms.
5. On confirmation: +20 neighbour bonus once, siren, SMS per recipient, centroid, direction, risk map.
6. Unconfirmed candidates expire as probable false alarms. All events go to the queue and sync when possible.

## Extending

- More nodes: add rows to `NODE_LAYOUT` and `NODE_KEYS` generation in `nexus/config.py`.
- Different thresholds or weights: `nexus/config.py` (section 5.2 block).
- New scenario: add an entry to `nexus/scenarios.py`; it appears in `python run.py --headless -s`.
  (Add a button in `web/index.html` to expose it in the dashboard.)

## Networked mode (four PCs)

```
 node PC x3: agent.py (Node + local page :8800)  --POST /net/uplink (frame)-->  centre PC: server.py
                                                  --POST /net/sync every 0.2 s: status, logs; reply: sim time,
                                                    world (fire, wind, sources), queued downlinks, commands
 centre PC: Sim + RemoteNode proxies + Channel + Gateway + Central + dashboard
```

- The node code is unchanged. `AgentSim` gives it a clock (centre time, interpolated between syncs), a copy of the
  world to sense, and a `RemoteChannel` that posts frames to the centre.
- At the centre, `RemoteNode` looks like a node to the gateway and dashboard. `Channel` still applies airtime,
  fading and collisions, then hands the frame to the gateway. Downlinks wait in the node's mailbox; the agent
  delivers them only if its own receive window was open.
- Speed is capped at 30× so network delay stays small compared with a 250 ms receive window.
