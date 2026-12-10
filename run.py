#!/usr/bin/env python3
"""NEXUS / PyroNet Adaptive: 3-node + gateway + central-platform simulator.

  python run.py                      -> everything on this PC, dashboard at http://127.0.0.1:8765
  python run.py --headless -s wildfire --minutes 12   -> text run, no browser

Four PCs (3 nodes + 1 centre):
  centre PC :  python run.py --role centre --remote 1,2,3
  node PC 1 :  python run.py --role node --id 1 --centre <centre-ip>:8765
  node PC 2 :  python run.py --role node --id 2 --centre <centre-ip>:8765
  node PC 3 :  python run.py --role node --id 3 --centre <centre-ip>:8765
"""
import argparse
import os
import sys
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from nexus.engine import Sim            # noqa: E402
from nexus.scenarios import SCENARIOS   # noqa: E402
from nexus import server                # noqa: E402


def headless(args):
    sim = Sim(seed=args.seed, data_dir=os.path.join(HERE, "data"))
    sim.speed = 1.0
    if args.scenario:
        sim.control("scenario", name=args.scenario)
    sim.run_until(args.minutes * 60.0)
    for e in sim.logbuf:
        if e["src"].startswith("NODE") and "mode" not in e["text"]:
            continue
        print("%s  %-8s %-5s %s" % (e["clock"], e["src"], e["lvl"], e["text"]))
    snap = sim.snapshot()
    inc = snap["gateway"]["incident"] or (snap["gateway"]["closed"] or [None])[-1]
    print("\n--- summary ---")
    print("metrics:", {k: v for k, v in snap["metrics"].items()})
    if inc:
        print("incident:", inc["id"], inc["state"], "score", inc["score"], "centroid", inc.get("centroid"), "direction", inc.get("direction"))


def lan_ips():
    import socket
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))          # no packet is sent; this only selects the LAN interface
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        ips.update(i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


def run_centre(args):
    remote = [int(x) for x in args.remote.split(",") if x.strip()] if args.remote else [1, 2, 3]
    sim = Sim(seed=args.seed, data_dir=os.path.join(HERE, "data"), remote=remote)
    host = args.host if args.host != "127.0.0.1" else "0.0.0.0"
    srv = server.serve(sim, host, args.port, token=args.token)
    ips = lan_ips() or ["<this-pc-ip>"]
    print("NEXUS centre (gateway + central platform + dashboard) is running.")
    print("Dashboard, on any PC of the network:  " + "   ".join("http://%s:%d" % (ip, args.port) for ip in ips))
    print("Now start one node agent on each node PC:")
    for i in remote:
        print("    python run.py --role node --id %d --centre %s:%d%s" % (i, ips[0], args.port, " --token ****" if args.token else ""))
    print("Waiting for agents. If a node cannot connect, allow TCP port %d in this PC's firewall. (Ctrl+C to stop)" % args.port)
    if not args.no_browser:
        try:
            webbrowser.open("http://127.0.0.1:%d" % args.port)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


def run_node(args):
    from nexus.agent import Agent
    if not args.centre:
        raise SystemExit("--centre <ip>:<port> is required, for example:  python run.py --role node --id 1 --centre 192.168.1.10:8765")
    centre = args.centre if ":" in args.centre else "%s:%d" % (args.centre, args.port)
    Agent(args.id, centre, token=args.token, ui_port=args.ui_port, seed=args.seed).run()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--role", choices=("all", "centre", "center", "node"), default="all",
                    help="all = everything on this PC (default); centre = gateway + platform + dashboard; node = one field node")
    ap.add_argument("--remote", default="", help="centre: node ids served by other PCs (default 1,2,3)")
    ap.add_argument("--id", type=int, default=1, help="node: which node this PC is (1, 2 or 3)")
    ap.add_argument("--centre", default="", help="node: address of the centre, e.g. 192.168.1.10:8765")
    ap.add_argument("--token", default="", help="optional shared secret between centre and nodes")
    ap.add_argument("--ui-port", type=int, default=8800, help="node: port of this node's own page")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--headless", action="store_true", help="run a scenario in the terminal and print the log")
    ap.add_argument("-s", "--scenario", choices=sorted(SCENARIOS), help="scenario for --headless")
    ap.add_argument("--minutes", type=float, default=12.0)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    if args.role == "node":
        return run_node(args)
    if args.role in ("centre", "center"):
        return run_centre(args)
    if args.headless:
        return headless(args)
    sim = Sim(seed=args.seed, data_dir=os.path.join(HERE, "data"))
    srv = server.serve(sim, args.host, args.port)
    url = "http://%s:%d" % (args.host, args.port)
    print("NEXUS simulator running at %s   (Ctrl+C to stop)" % url)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
