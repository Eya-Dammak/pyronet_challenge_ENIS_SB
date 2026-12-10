"""Scripted scenarios: each step is (seconds after start, action, kwargs, narration).
They reproduce the situations of the report (5.7 worked example, 6.2 failure table)."""

SCENARIOS = {
    "false_alarm": {
        "title": "False alarm: barbecue next to node 2",
        "goal": "An isolated node can reach Alert but is never Confirmed. Neighbours are woken, nobody corroborates, the incident expires.",
        "steps": [
            (0, "wind", {"wind_from": 315, "speed": 5}, "Normal day. Wind from the north-west."),
            (20, "source", {"node": 2, "kind": "barbecue", "duration": 200}, "A family lights a barbecue right next to node 2."),
            (330, None, {}, "Barbecue is out. Watch node 2 return to Normal and the incident expire as a probable false alarm."),
        ],
    },
    "wildfire": {
        "title": "Wildfire: detect, confirm, locate, alert",
        "goal": "Node detects, gateway confirms with neighbours, siren + SMS, provisional location and direction, exploratory risk map.",
        "steps": [
            (0, "wind", {"wind_from": 315, "speed": 5}, "Dry day, 5 m/s wind from the north-west."),
            (15, "ignite", {"x": 380, "y": 330}, "A fire starts in the forest between the nodes."),
            (400, None, {}, "Responders arrive. Operator confirms the incident and labels it for model training."),
            (400, "operator", {"where": "gateway", "action": "confirm"}, None),
        ],
    },
    "offline": {
        "title": "Offline resilience: no Internet, no 2G",
        "goal": "Internet and cellular are lost before the fire. The siren still sounds, SMS retry, events queue locally and sync without duplicates.",
        "steps": [
            (0, "link", {"which": "internet", "up": False}, "The Internet backhaul is down."),
            (1, "link", {"which": "cell", "up": False}, "Cellular coverage is lost too."),
            (20, "ignite", {"x": 380, "y": 330}, "Fire starts while the site is isolated."),
            (420, "link", {"which": "cell", "up": True}, "Cellular returns: pending SMS go out."),
            (480, "link", {"which": "internet", "up": True}, "Internet returns: the queue is flushed, central de-duplicates."),
        ],
    },
    "node_loss": {
        "title": "Node destroyed by the fire",
        "goal": "A silent node whose neighbours are in alert raises the risk instead of being treated as safe.",
        "steps": [
            (0, "wind", {"wind_from": 315, "speed": 5}, "Wind from the north-west."),
            (10, "ignite", {"x": 380, "y": 330}, "Fire starts close to node 2."),
            (200, "node_kill", {"node": 2}, "The fire destroys node 2."),
            (700, None, {}, "Silent-node alarm should have fired while neighbours were in alert."),
        ],
    },
    "security": {
        "title": "Security: forged and replayed frames",
        "goal": "Packets are authenticated with per-node keys and sequence numbers; forged or replayed frames cannot raise an alarm.",
        "steps": [
            (30, "attack", {"kind": "forged", "node": 1}, "Attacker transmits a forged 'score 79' frame in node 1's name."),
            (400, "attack", {"kind": "replay", "node": 3}, "Attacker replays an old, validly signed frame from node 3."),
            (430, None, {}, "Both frames were rejected and logged. No incident was created."),
        ],
    },
}


def start_scenario(sim, name):
    sc = SCENARIOS.get(name)
    if sc is None:
        return
    sim.scenario = {"name": name, "title": sc["title"], "goal": sc["goal"], "t0": sim.t}
    sim.banner = {"text": sc["title"], "t": sim.t}
    sim.log("DIRECTOR", "info", "SCENARIO: %s" % sc["title"])
    sim.log("DIRECTOR", "info", sc["goal"])
    for t, action, kw, text in sc["steps"]:
        sim.after(t, _step, sim, action, kw, text)


def _step(sim, action, kw, text):
    if text:
        sim.log("DIRECTOR", "info", text)
        sim.banner = {"text": text, "t": sim.t}
    if action:
        # run directly (lock is already held by the event loop)
        fn = getattr(sim, "_c_" + action)
        fn(**kw)
