# PyroNet Adaptive: 3 nodes + gateway + central platform simulator

A live simulation of the solution in your report (NEXUS challenge, wildfire early warning). It has three field
nodes, one gateway and one central platform. Nodes detect, the gateway confirms, the platform coordinates.
Python standard library only. Nothing to install and no Internet needed.

## Run it

You need Python 3.9 or newer.

```bash
unzip nexus-sim.zip
cd nexus-sim
python run.py            # on Windows you can also use:  py run.py
```

Your browser opens at http://127.0.0.1:8765. If it doesn't, open that address yourself.
Stop with Ctrl+C. Use `python run.py --port 9000` if the port is busy.

Other commands:

```bash
python -m unittest discover -s tests -v          # 18 tests, each checks a claim from the report
python run.py --headless -s wildfire --minutes 10 # no browser: prints the event log and a summary
```

Scenarios for `-s`: `wildfire`, `false_alarm`, `offline`, `node_loss`, `security`.

## Run it on four PCs (3 nodes + 1 centre)

One PC is the centre: gateway, central platform and dashboard. Each of the other three PCs runs one field
node. The nodes' "radio" is a network call to the centre, which applies LoRa airtime, losses and collisions.

**You need:** 4 PCs on the same network (same Wi-Fi or switch; not a guest network that isolates devices),
Python 3.9+ and the unzipped folder on each PC.

1. **Centre PC.** Run:
   ```bash
   python run.py --role centre
   ```
   It prints the dashboard address (for example `http://192.168.1.20:8765`) and the exact command for each node.
   If a firewall prompt appears, allow Python on the private network. Otherwise allow inbound TCP port 8765.
2. **Node PC 1, 2 and 3.** One command on each, with that PC's own number and the centre's address:
   ```bash
   python run.py --role node --id 1 --centre 192.168.1.20:8765
   python run.py --role node --id 2 --centre 192.168.1.20:8765
   python run.py --role node --id 3 --centre 192.168.1.20:8765
   ```
   Each node PC shows its own page at http://127.0.0.1:8800 (readings, battery, log).
3. **Dashboard.** Open the centre's address in any browser on the network. Each node card shows the PC it is
   running on. Start with speed 10×; the networked mode accepts up to 30×.
4. **Make things happen.** Fire, wind, internet or 2G loss, scenarios and attacks are controlled on the
   dashboard. On each node PC's own page you can light a barbecue, shine sun, raise dust, break the CO sensor
   or cut power on that node only, which works well for showing the audience "this laptop is a node".
   *Reset* on the dashboard resets the nodes too.

Try it on one PC first, in four terminals (give each node a different page port):

```bash
python run.py --role centre --no-browser
python run.py --role node --id 1 --centre 127.0.0.1:8765 --ui-port 8801
python run.py --role node --id 2 --centre 127.0.0.1:8765 --ui-port 8802
python run.py --role node --id 3 --centre 127.0.0.1:8765 --ui-port 8803
```

If something doesn't link, the node page and the dashboard card say why:

| What you see | Fix |
|---|---|
| Node page: "cannot reach the centre" | Check the IP, that both PCs are on the same network, and the centre's firewall (TCP 8765). Test from the node PC: open `http://<centre-ip>:8765` in a browser |
| Dashboard card: "waiting for this node's PC" | That node's command is not running or cannot reach the centre |
| "node N is not a remote node on this centre" | Start the centre without `--remote`, or with a list that includes N |
| "wrong --token" | Use the same `--token word` on the centre and on every node |
| Two PCs started with the same `--id` | Give each PC its own id (1, 2, 3) |

Use only on a trusted private network: the dashboard has no password, so anyone on that network can open it
and press its controls. `--token word` (on the centre and all nodes) stops other programs from posing as a node.
PC clocks do not need to match: all PCs follow the centre's simulated clock.

## What you see

- **Chain strip (top):** Detect, Communicate, Coordinate, Respond, coloured from live state.
- **Map:** nodes (colour = level, ring thickness = sampling mode), 200 m neighbour links, gateway with siren
  rings, the village, wind, fire and smoke plume, LoRa packets in flight, the gateway's provisional centre and
  direction, and the exploratory risk map.
- **Right column:** each node (score history, readings, battery, autonomy, duty cycle), the gateway (what it
  knows about each node, incident, SMS in French and Arabic), the central platform (incident status,
  audit trail), and the report's own KPIs measured in this run.
- **Try it panel:** scenarios, place a fire by clicking the map, barbecue / sunlight / dust next to a node,
  wind, cloudy days, break Internet / 2G / Raspberry Pi / gateway board, add radio loss, destroy a node,
  fail or freeze a sensor, forged or replayed frames, change the confirmation rule.

## Suggested 2-minute demo (Phase 2)

Set speed to 30× first.

1. **False alarm.** Click *False alarm*. Node 2 reaches Alert, neighbours are woken, nobody corroborates, the
   incident expires. The siren never sounds. (Report 3, 8: a node never confirms alone.)
2. **Wildfire.** Click *Wildfire*. Fire is detected in about 3 minutes of simulated time, the gateway
   confirms with a neighbour, the siren sounds, 4 SMS go out, and the map shows a provisional location,
   direction and exploratory risk map.
3. **Offline.** Click *Offline resilience*. Siren still works, SMS wait for 2G, events queue and sync without
   duplicates when the Internet returns. (Report 4.7, 6.2.)
4. Optionally *Node destroyed* and *Forged and replayed frames*.

## How it maps to the report

| Report | In the simulator |
|---|---|
| 4.2, 5.1 | `nexus/node.py`: range check, failed-read flag, stuck-value check, median filter, baseline correction, rate-of-rise |
| 5.2 | Score weights 20 / 25 / 20 / 15, flame as confirming bonus, node cap 79, levels at 30 / 60 / 80 |
| 5.3 | Normal 60 s, Vigilance 30 s, Fire 10 s; neighbour SET_MODE applied at a fixed receive window (worst case 30 s, measured and shown) |
| 4.4 | Real LoRa airtime formula, 22-byte frame (18 payload + 4 MAC), duty-cycle accounting, 3 retries with jitter, ACKs, collisions |
| 4.5 | Current model: 100 mA active, 1 mA sleep, 120 mA TX, 2 × 3000 mAh at 80 %, 3 W panel at 60 %. Normal mode comes out near 600 mAh/day as in the report |
| 5.5, 5.6 | `nexus/gateway.py`: gateway clock is the reference (nodes have clock offsets), dedup, corroboration, +20 bonus once per incident, weighted centroid, provisional direction, exploratory risk map |
| 4.6, 6.2 | Board vs Raspberry Pi: with the Pi down the board still sounds a fail-safe siren; silent-node alarm; degraded sensors never look normal |
| 4.7 | `nexus/central.py`: ingest + dedup by event id, automatic level kept apart from the operator's decision, audit log (`data/audit.jsonl`), operator labels (`data/labels.csv`) |
| 4.8, 9.2 | SMS adapted to household, farmer, municipality, Civil Protection, in French and Arabic; Telegram only with Internet |
| 8 | Per-node HMAC keys and sequence numbers: forged and replayed frames are rejected |

More detail in `docs/ARCHITECTURE.md`.

## Calls I made that you should know about

- **Confirmation window is 120 s, not 60 s.** The report says 60 s "to be tested". With 200 m spacing and
  5 m/s wind, smoke can take longer than 60 s to reach a neighbour. You can switch it to 60 s in the panel.
- **"Two neighbouring nodes" needs 3 nodes with 3 sensors in this prototype.** The default here is 2 nodes
  (origin + 1 corroborating neighbour). A selector switches to all 3. Below 2 is not possible: an isolated
  node can never confirm.
- **The report is inconsistent about the siren.** Section 4.8 says siren at Alert, section 5.7 says after
  confirmation. Default here: siren at Confirmed. A selector switches to Alert.
- **Spread direction is shown with its disagreement.** It blends wind and detection order, and the dashboard
  displays both bearings and whether they agree, labelled provisional.
- **Pi down:** reports are not buffered for later; only the board's fail-safe siren runs.

## Limits (be upfront about these in the presentation)

- The smoke, heat and CO model is deliberately simple and made up for the demo. Thresholds are not
  calibrated. Every number the simulator shows is a simulation result, not evidence. The report itself says
  detection time, autonomy, spacing and coverage need bench and field validation.
- The challenge rules say Phase 2 expects a genuine physical sensing or communication component, and
  software-only submissions are not accepted. This simulator supports your demo but does not replace your
  ESP32 / LoRa prototype.

## Files

```
run.py            start the dashboard or a headless run
nexus/            simulation (config, lora, world, node, gateway, central, engine, scenarios, server,
                  remote + agent for the four-PC mode)
web/              dashboard (index.html, app.js, style.css), works offline
tests/            behavioural tests (test_sim.py) and a localhost four-process test (test_network.py)
data/             audit.jsonl and labels.csv are written here while it runs
```

Every threshold and constant is in `nexus/config.py`, with the report section it comes from.
