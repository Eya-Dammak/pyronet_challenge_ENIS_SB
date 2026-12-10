"""Tiny dependency-free HTTP server: serves the dashboard and a JSON API,
and advances the simulation in a background thread."""
import json
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


def make_handler(sim, token=None):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/net/ping":
                return self._send(200, b'{"ok": true, "role": "centre"}', "application/json")
            if path == "/api/state":
                return self._send(200, json.dumps(sim.snapshot()).encode("utf-8"), "application/json")
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if path == "/":
                path = "/index.html"
            full = os.path.normpath(os.path.join(WEB, path.lstrip("/")))
            if not full.startswith(WEB) or not os.path.isfile(full):
                return self._send(404, b"not found", "text/plain")
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            with open(full, "rb") as f:
                self._send(200, f.read(), ctype + ("; charset=utf-8" if ctype.startswith("text") or "javascript" in ctype else ""))

        def do_POST(self):
            if self.path not in ("/api/control", "/net/sync", "/net/uplink"):
                return self._send(404, b"not found", "text/plain")
            n = int(self.headers.get("Content-Length", 0))
            try:
                req = json.loads(self.rfile.read(n) or b"{}")
                if self.path.startswith("/net/"):
                    if token and self.headers.get("X-Token", "") != token:
                        return self._send(403, b'{"ok": false, "error": "wrong --token"}', "application/json")
                    res = sim.net_sync(req) if self.path == "/net/sync" else sim.net_uplink(req)
                    return self._send(200, json.dumps(res).encode("utf-8"), "application/json")
                action = req.pop("action")
                res = sim.control(action, **req)
            except Exception as e:  # report bad requests to the UI instead of crashing the thread
                res = {"ok": False, "error": str(e)}
            self._send(200, json.dumps(res).encode("utf-8"), "application/json")

    return H


def start_clock(sim):
    def loop():
        last = time.monotonic()
        while True:
            time.sleep(0.05)
            now = time.monotonic()
            dt, last = now - last, now
            try:
                sim.advance(min(dt, 0.5))
            except Exception as e:
                sim.log("SIM", "err", "internal error: %r" % (e,))
    th = threading.Thread(target=loop, daemon=True)
    th.start()
    return th


def serve(sim, host="127.0.0.1", port=8765, token=None):
    start_clock(sim)
    srv = ThreadingHTTPServer((host, port), make_handler(sim, token))
    srv.daemon_threads = True
    return srv
