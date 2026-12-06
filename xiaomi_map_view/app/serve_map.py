#!/usr/bin/env python3
"""Local map view for the vacuum.

1. Opening the page shows the saved setup (map.png + map_data.json) straight away.
2. In the background the server fetches the current map from the Xiaomi cloud and the page swaps in the
   new image, map id and room list when it arrives. A slow or failed fetch never blocks the page.
3. If there is no saved Xiaomi session (or it expired), the page offers a sign-in with CAPTCHA/email-code steps.

Run standalone (python serve_map.py) or as a Home Assistant add-on (--addon, behind Home Assistant's ingress).
"""
import argparse
import json
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import extract_map as em
from login_flow import LoginFlow

HERE = os.path.dirname(os.path.abspath(__file__))
ADDON_OPTIONS = "/data/options.json"
INGRESS_PEERS = {"172.30.32.2", "127.0.0.1"}  # the Supervisor's ingress proxy (and local health checks)


class Refresher:
    """Runs at most one cloud fetch at a time and reports its progress."""

    def __init__(self, out, entity):
        self.out, self.entity = out, entity
        self._lock = threading.Lock()
        self.status = {"state": "idle", "message": "", "started": None, "finished": None}

    def snapshot(self):
        with self._lock:
            return dict(self.status, now=time.time())

    def _set(self, **kw):
        with self._lock:
            self.status.update(kw)

    def start(self):
        with self._lock:
            if self.status["state"] == "fetching":
                return
            self.status = {"state": "fetching", "message": "Asking Xiaomi for the current map...",
                           "started": time.time(), "finished": None}
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            session = em.load_session(self.out)
            if session is None:
                raise RuntimeError("Not signed in to Xiaomi yet.")
            state = session["state"]
            try:
                map_data, name = em.fetch_map(session["device"], self.out, state.get("host"), state["device"]["token"])
            except RuntimeError:
                # Most likely an expired service token: renew it from the passToken (no CAPTCHA) and retry once.
                self._set(message="Renewing the Xiaomi session...")
                if not em.renew_session(self.out):
                    raise RuntimeError("Xiaomi didn't accept the saved session (it may have expired, or the cloud is slow). Sign in again if this keeps happening.")
                session = em.load_session(self.out)
                map_data, name = em.fetch_map(session["device"], self.out, state.get("host"), state["device"]["token"])
            em.write_outputs(map_data, name, state["device"]["model"], state["api"], self.out,
                             self.entity or state.get("entity") or "vacuum.my_vacuum")
            self._set(state="done", message="Map updated.", finished=time.time())
        except Exception as exc:  # report anything to the page instead of dying silently in the thread
            self._set(state="error", message=str(exc), finished=time.time())


def make_handler(out, refresher, flow, entity, country, allowed_peers):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype="application/json"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _file(self, path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                return self._send(404, {"error": "not found"})
            self._send(200, data, mimetypes.guess_type(path)[0] or "application/octet-stream")

        def _peer_ok(self):
            if allowed_peers and self.client_address[0] not in allowed_peers:
                self._send(403, {"error": "forbidden"})
                return False
            return True

        def _setup(self):
            try:
                with open(os.path.join(out, "map_data.json")) as f:
                    data = json.load(f)
            except (OSError, ValueError):
                data = {"empty": True}
            logged_in = os.path.exists(os.path.join(out, em.SESSION_FILE))
            saved_entity = None
            if logged_in:
                try:
                    with open(os.path.join(out, em.SESSION_FILE)) as f:
                        saved_entity = json.load(f).get("entity")
                except (OSError, ValueError):
                    pass
            if not data.get("empty"):
                # Older map_data.json files lack these fields; derive them from what is on disk.
                if data.get("fetched_at") is None:
                    data["fetched_at"] = int(os.path.getmtime(os.path.join(out, "map_data.json")))
                if "roidmi" in data.get("model", ""):
                    raw = os.path.join(out, f"map_data_{data['model']}.gz")
                    if data.get("map_id") is None:
                        data["map_id"] = em.roidmi_map_id(raw)
                    if "run_rooms" not in data:
                        data.update(em.roidmi_run_info(raw))
            data.update(entity=entity or saved_entity or "vacuum.my_vacuum", logged_in=logged_in, country=country)
            return data

        def do_GET(self):
            if not self._peer_ok():
                return
            route = self.path.split("?")[0]
            if route == "/":
                return self._file(os.path.join(HERE, "map_view.html"))
            if route == "/map.png":
                return self._file(os.path.join(out, "map.png"))
            if route == "/api/setup":
                return self._send(200, self._setup())
            if route == "/api/status":
                return self._send(200, refresher.snapshot())
            self._send(404, {"error": "not found"})

        def do_POST(self):
            # The custom header can't be sent cross-site without a CORS preflight, which we never grant.
            if not self._peer_ok():
                return
            if self.headers.get("X-Map-View") != "1":
                return self._send(403, {"error": "forbidden"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            except (ValueError, OSError):
                return self._send(400, {"error": "bad request"})
            r = self.path
            if r == "/api/refresh":
                refresher.start()
                return self._send(200, refresher.snapshot())
            if r == "/api/auth/start":
                return self._send(200, flow.start(body.get("username"), body.get("password"), body.get("country")))
            if r == "/api/auth/captcha":
                return self._send(200, flow.captcha(body.get("code")))
            if r == "/api/auth/verify":
                return self._send(200, flow.verify(body.get("code")))
            if r == "/api/auth/device":
                return self._send(200, flow.choose_device(body.get("index")))
            self._send(404, {"error": "not found"})

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(HERE, "output"))
    ap.add_argument("--entity", help="HA vacuum entity id used in the generated service calls")
    ap.add_argument("--country", help="Xiaomi region to preselect on the sign-in form")
    ap.add_argument("--host", help="Vacuum LAN IP (Roborock-style models only)")
    ap.add_argument("--bind", default="127.0.0.1",
                    help="Address to listen on. Use 0.0.0.0 to reach it from other devices on your LAN "
                         "(it has no login, so anyone on the network could open the map).")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--addon", action="store_true",
                    help="Home Assistant add-on mode: options from /data/options.json, data in /data, "
                         "only the ingress proxy may connect")
    args = ap.parse_args()

    allowed_peers = None
    if args.addon:
        try:
            with open(ADDON_OPTIONS) as f:
                opts = json.load(f)
        except (OSError, ValueError):
            opts = {}
        args.out = "/data/output"
        args.bind = "0.0.0.0"
        args.entity = args.entity or opts.get("entity") or None
        args.country = args.country or opts.get("country") or None
        args.host = args.host or opts.get("host") or None
        allowed_peers = INGRESS_PEERS
    os.makedirs(args.out, exist_ok=True)

    refresher = Refresher(args.out, args.entity)
    flow = LoginFlow(args.out, args.entity, args.host)
    handler = make_handler(args.out, refresher, flow, args.entity, args.country, allowed_peers)
    server = ThreadingHTTPServer((args.bind, args.port), handler)
    print(f"Map view: http://{'localhost' if args.bind == '127.0.0.1' else args.bind}:{args.port}/", flush=True)
    if args.bind != "127.0.0.1" and not args.addon:
        print("Warning: no authentication; anyone who can reach this port can see the map and trigger refreshes.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
