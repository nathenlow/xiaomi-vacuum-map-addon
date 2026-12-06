#!/usr/bin/env python3
"""Web app for your Xiaomi vacuums: live map, controls and settings, for any number of devices.

  * The page opens on the saved map and state straight away; the current map is fetched from the Xiaomi
    cloud in the background, and the vacuum itself is read and controlled over the local network.
  * Sign-in (CAPTCHA and email/SMS code included) and adding devices happen in the page.

Run standalone (python serve_map.py) or as a Home Assistant add-on (--addon, behind Home Assistant's ingress).
"""
import argparse
import json
import mimetypes
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import control
import extract_map as em
import login_flow
from login_flow import LoginFlow
from store import Store

HERE = os.path.dirname(os.path.abspath(__file__))
INGRESS_PEERS = {"172.30.32.2", "127.0.0.1"}  # the Supervisor's ingress proxy (and local health checks)
DEVICE_ROUTE = re.compile(r"^/api/d/([A-Za-z0-9._-]+)/([a-z_]+(?:\.png)?)$")


class Refresher:
    """Fetches one device's map from the cloud, at most one fetch at a time, and reports its progress."""

    def __init__(self, store, did):
        self.store, self.did = store, did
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

    def _fetch(self, entry):
        loaded = self.store.load_connector()
        if loaded is None:
            raise RuntimeError("Not signed in to Xiaomi yet.")
        device = em.make_device(loaded[0], entry)
        return em.fetch_map(device, self.store.device_dir(self.did), entry.get("ip"), entry["token"])

    def _run(self):
        try:
            entry = self.store.get(self.did)
            if entry is None:
                raise RuntimeError("Unknown device.")
            try:
                map_data, name = self._fetch(entry)
            except RuntimeError:
                # Most likely an expired service token: renew it from the passToken (no CAPTCHA) and retry once.
                self._set(message="Renewing the Xiaomi session...")
                if not em.renew_session(self.store):
                    raise RuntimeError("Xiaomi didn't accept the saved session (it may have expired, or the cloud "
                                       "is slow). Sign in again if this keeps happening.")
                map_data, name = self._fetch(entry)
            em.write_outputs(map_data, name, entry["model"], entry["api"], self.store.device_dir(self.did), None)
            self._set(state="done", message="Map updated.", finished=time.time())
        except Exception as exc:  # report anything to the page instead of dying silently in the thread
            self._set(state="error", message=str(exc), finished=time.time())


class Runtime:
    """Per-device Refresher and Controller, created on first use and rebuilt when the device's settings change."""

    def __init__(self, store):
        self.store = store
        self._lock = threading.Lock()
        self._items = {}

    def get(self, did):
        entry = self.store.get(did)
        if entry is None:
            return None
        with self._lock:
            item = self._items.get(did)
            if item is None or item["entry"] != entry:
                old = item["refresher"] if item else Refresher(self.store, did)
                item = {"entry": entry, "refresher": old, "controller": control.Controller(self.store, entry)}
                self._items[did] = item
            return item

    def forget(self, did):
        with self._lock:
            self._items.pop(did, None)


def public(entry):
    """A device entry without its token."""
    return {k: entry.get(k) for k in ("did", "name", "nickname", "model", "ip", "country")}


def make_handler(store, runtime, flow, allowed_peers):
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

        # -- reading ----------------------------------------------------------------------------------

        def _app(self):
            return {"logged_in": store.has_account(), "devices": [public(d) for d in store.devices()]}

        def _map_setup(self, did):
            out = store.device_dir(did)
            try:
                with open(os.path.join(out, "map_data.json")) as f:
                    data = json.load(f)
            except (OSError, ValueError):
                return {"empty": True}
            if data.get("fetched_at") is None:
                data["fetched_at"] = int(os.path.getmtime(os.path.join(out, "map_data.json")))
            return data

        def do_GET(self):
            if not self._peer_ok():
                return
            route = self.path.split("?")[0]
            if route == "/":
                return self._file(os.path.join(HERE, "map_view.html"))
            if route == "/api/app":
                return self._send(200, self._app())
            if route == "/api/devices/available":
                rows, error = login_flow.available_devices(store)
                return self._send(200, {"devices": rows, "error": error})
            m = DEVICE_ROUTE.match(route)
            item = runtime.get(m.group(1)) if m else None
            if not item:
                return self._send(404, {"error": "not found"})
            did, what = m.group(1), m.group(2)
            if what == "map.png":
                return self._file(os.path.join(store.device_dir(did), "map.png"))
            if what == "rooms.png":      # per-pixel room ids, for tapping a room anywhere on it
                return self._file(os.path.join(store.device_dir(did), "rooms.png"))
            if what == "setup":
                return self._send(200, dict(self._map_setup(did), device=public(item["entry"])))
            if what == "status":
                return self._send(200, item["refresher"].snapshot())
            try:
                if what == "state":
                    return self._send(200, item["controller"].state())
                if what == "caps":
                    return self._send(200, item["controller"].caps())
            except control.ControlError as exc:
                return self._send(200, {"error": str(exc)})
            self._send(404, {"error": "not found"})

        # -- changing things --------------------------------------------------------------------------

        def do_POST(self):
            # The custom header can't be sent cross-site without a CORS preflight, which we never grant.
            if not self._peer_ok():
                return
            if self.headers.get("X-Map-View") != "1":
                return self._send(403, {"error": "forbidden"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                if not isinstance(body, dict):
                    raise ValueError
            except (ValueError, OSError):
                return self._send(400, {"error": "bad request"})
            route = self.path
            if route == "/api/auth/start":
                return self._send(200, flow.start(body.get("username"), body.get("password"), body.get("country")))
            if route == "/api/auth/captcha":
                return self._send(200, flow.captcha(body.get("code")))
            if route == "/api/auth/verify":
                return self._send(200, flow.verify(body.get("code")))
            if route == "/api/auth/devices":
                return self._send(200, flow.choose_devices(body.get("indexes")))
            if route == "/api/devices/add":
                entry, error = login_flow.add_device(store, str(body.get("did", "")), (body.get("ip") or "").strip() or None)
                return self._send(200, {"device": public(entry) if entry else None, "error": error})
            m = DEVICE_ROUTE.match(route)
            item = runtime.get(m.group(1)) if m else None
            if not item:
                return self._send(404, {"error": "not found"})
            did, what = m.group(1), m.group(2)
            if what == "refresh":
                item["refresher"].start()
                return self._send(200, item["refresher"].snapshot())
            if what == "update":
                entry = store.update(did, ip=(body.get("ip") or "").strip() or None,
                                     nickname=(body.get("nickname") or "").strip() or None)
                return self._send(200, {"device": public(entry)})
            if what == "remove":
                store.remove(did)
                runtime.forget(did)
                return self._send(200, {"ok": True})
            ctl = item["controller"]
            try:
                if what == "command":
                    ctl.command(str(body.get("name", "")), body.get("args"))
                elif what == "setting":
                    ctl.set_setting(body.get("ref") or [], body.get("value"))
                elif what == "reset":
                    ctl.reset_consumable(body.get("ref") or [])
                else:
                    return self._send(404, {"error": "not found"})
            except control.ControlError as exc:
                return self._send(200, {"ok": False, "error": str(exc)})
            self._send(200, {"ok": True})

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=os.path.join(HERE, "output"), help="Folder for saved login, devices and maps")
    ap.add_argument("--bind", default="127.0.0.1",
                    help="Address to listen on. Use 0.0.0.0 to reach it from other devices on your LAN "
                         "(it has no login, so anyone on the network could open the app).")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--addon", action="store_true",
                    help="Home Assistant add-on mode: data in /data, only the ingress proxy may connect")
    args = ap.parse_args()

    allowed_peers = None
    if args.addon:
        args.data, args.bind, allowed_peers = "/data", "0.0.0.0", INGRESS_PEERS

    store = Store(args.data)
    handler = make_handler(store, Runtime(store), LoginFlow(store), allowed_peers)
    server = ThreadingHTTPServer((args.bind, args.port), handler)
    print(f"Vacuum app: http://{'localhost' if args.bind == '127.0.0.1' else args.bind}:{args.port}/", flush=True)
    if args.bind != "127.0.0.1" and not args.addon:
        print("Warning: no authentication; anyone who can reach this port can control your vacuums.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
