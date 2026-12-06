"""Read a vacuum's state and send it commands. Local first (miot_local), the Xiaomi cloud only as a fallback.

The web page never sends raw MIoT ids: it names a command ("start", "dock", "clean_rooms" ...) or a setting that
exists in the model's spec, and this module validates it. That keeps the HTTP API small and safe to expose.
"""
import json
import os
import threading
import time

import extract_map as em
import miot_spec
from miot_local import MiotError, MiotLocal

STATE_TTL = 2.0  # seconds a state read is reused, so several open pages don't each hit the vacuum


class ControlError(Exception):
    pass


class CloudMiot:
    """Same get/set/action interface as MiotLocal, through the Xiaomi cloud (used when the LAN path fails)."""

    def __init__(self, store, entry):
        self.store, self.entry = store, entry

    def _call(self, path, data):
        for attempt in (0, 1):
            loaded = self.store.load_connector()
            if loaded is None:
                raise MiotError("Not signed in to Xiaomi.")
            c, _ = loaded
            url = c.get_api_url(self.entry["country"]) + path
            reply = c.execute_api_call_encrypted(url, {"data": json.dumps(data, separators=(",", ":"))})
            if reply and reply.get("code") == 0 and "result" in reply:
                return reply["result"]
            if attempt == 0 and not em.renew_session(self.store):
                break
        raise MiotError("The Xiaomi cloud didn't accept the request.")

    def get(self, props):
        did = self.entry["did"]
        result = self._call("/miotspec/prop/get", {"params": [{"did": did, "siid": s, "piid": p} for s, p in props],
                                                   "datasource": 1})
        return {(r["siid"], r["piid"]): r["value"] for r in result if r.get("code") == 0 and "value" in r}

    def set(self, siid, piid, value):
        result = self._call("/miotspec/prop/set", {"params": [{"did": self.entry["did"], "siid": siid, "piid": piid,
                                                               "value": value}]})
        if (result or [{}])[0].get("code") not in (0, 1):
            raise MiotError("The cloud rejected the setting.")

    def action(self, siid, aiid, params=None):
        result = self._call("/miotspec/action", {"params": {"did": self.entry["did"], "siid": siid, "aiid": aiid,
                                                            "in": params or []}})
        if (result or {}).get("code") not in (0, 1):
            raise MiotError("The cloud rejected the command.")
        return (result or {}).get("out", [])


class Controller:
    def __init__(self, store, entry):
        self.store, self.entry = store, entry
        self._lock = threading.Lock()
        self._caps = None
        self._cache = (0.0, None)
        self._local = MiotLocal(entry["ip"], entry["token"]) if entry.get("ip") else None
        self._cloud = CloudMiot(store, entry)

    # -- capabilities -------------------------------------------------------------------------------------

    def caps(self):
        """The model's capability description (from its cached spec)."""
        if self._caps is None:
            try:
                spec = miot_spec.fetch_spec(self.entry["model"], self.store.spec_dir())
            except Exception as exc:
                raise ControlError(f"Couldn't load the device spec for {self.entry['model']}: {exc}")
            self._caps = miot_spec.describe(spec)
        return self._caps

    def _refs(self):
        c = self.caps()
        refs = {tuple(r) for r in c["props"].values()}
        refs |= {tuple(s["ref"]) for s in c["settings"] + c["sensors"]}
        return sorted(refs)

    # -- transport ----------------------------------------------------------------------------------------

    def _do(self, op, *args):
        """Run op on the local transport, falling back to the cloud. Returns (result, via)."""
        if self._local is not None:
            try:
                return getattr(self._local, op)(*args), "local"
            except MiotError as exc:
                local_error = exc
        else:
            local_error = MiotError("No IP address set for this vacuum.")
        try:
            return getattr(self._cloud, op)(*args), "cloud"
        except MiotError as exc:
            raise ControlError(f"{local_error} The cloud fallback failed too: {exc}")

    # -- state --------------------------------------------------------------------------------------------

    def state(self, force=False):
        with self._lock:
            at, cached = self._cache
            if cached and not force and time.monotonic() - at < STATE_TTL:
                return cached
            caps = self.caps()
            values, via = self._do("get", self._refs())
            by_key = {f"{s}-{p}": v for (s, p), v in values.items()}
            out = {"via": via, "values": by_key, "at": int(time.time())}
            known = {k: by_key.get("-".join(map(str, ref))) for k, ref in caps["props"].items()}
            for key in ("status", "fault"):
                ref = caps["props"].get(key)
                entry = next((s for s in caps["sensors"] if s["ref"] == ref), None)
                if entry and known.get(key) is not None:
                    known[key + "_label"] = miot_spec.value_label(entry, known[key])
            out["known"] = known
            self._cache = (time.monotonic(), out)
            return out

    # -- commands -----------------------------------------------------------------------------------------

    def _map_id(self):
        try:
            with open(os.path.join(self.store.device_dir(self.entry["did"]), "map_data.json")) as f:
                return json.load(f).get("map_id")
        except (OSError, ValueError):
            return None

    def _act(self, key, params=None):
        ref = self.caps()["acts"].get(key)
        if ref is None:
            raise ControlError(f"This model has no '{key}' command.")
        result, via = self._do("action", ref[0], ref[1], params or [])
        # Shown in the add-on log, to see exactly what was sent and what the vacuum answered.
        print(f"[control] {self.entry['did']} {key} {ref} via {via}: {params} -> {result}", flush=True)
        self._cache = (0.0, None)

    def _sweep(self, mode, segments):
        """MIoT start-sweep: [mode, '{"mapId": ..., "segmentId": [...]}']  (mode 1 = whole map, 2 = rooms)."""
        map_id = self._map_id()
        if map_id is None:
            raise ControlError("The map id isn't known yet. Refresh the map first.")
        self._act("sweep", [mode, json.dumps({"mapId": map_id, "segmentId": segments}, separators=(", ", ": "))])

    def _areas(self, areas):
        """Zone clean, as Mi Home sends it: [2, '{"MapId": N, "ExtraAreas": [{... "vertexs": [[x,y] x4] ...}]}']."""
        if not isinstance(areas, list) or not 1 <= len(areas) <= 10:
            raise ControlError("Draw 1 to 10 areas.")
        map_id = self._map_id()
        if map_id is None:
            raise ControlError("The map id isn't known yet. Refresh the map first.")
        extra = []
        for i, a in enumerate(areas):
            try:
                x0, x1 = sorted((int(round(a["x0"])), int(round(a["x1"]))))
                y0, y1 = sorted((int(round(a["y0"])), int(round(a["y1"]))))
            except (KeyError, TypeError, ValueError):
                raise ControlError("That area isn't valid.")
            if x1 - x0 < 100 or y1 - y0 < 100 or max(abs(x0), abs(x1), abs(y0), abs(y1)) > 100000:
                raise ControlError("That area is too small or off the map.")
            extra.append({"name": "划区", "id": 300 + i, "tag": "4",
                          "vertexs": [[x0, y1], [x1, y1], [x1, y0], [x0, y0]], "active": "normal", "mode": "area"})
        self._act("sweep", [2, json.dumps({"MapId": map_id, "ExtraAreas": extra}, ensure_ascii=False, separators=(",", ":"))])

    def command(self, name, args=None):
        args = args or {}
        if name == "start":                       # "Whole map"
            if "sweep" in self.caps()["acts"]:
                return self._sweep(1, [])
            return self._act("start")
        if name == "clean_rooms":                 # "Partition"
            ids = args.get("ids")
            if not isinstance(ids, list) or not ids or not all(isinstance(i, int) for i in ids):
                raise ControlError("Pick at least one room.")
            return self._sweep(2, ids)
        if name == "clean_areas":                 # "Area": rectangles in vacuum coordinates (mm)
            return self._areas(args.get("areas"))
        simple = {"pause": "pause", "resume": "resume", "stop": "stop", "dock": "dock", "find": "find",
                  "dust": "dust"}
        if name in simple:
            return self._act(simple[name])
        raise ControlError(f"Unknown command '{name}'.")

    def set_setting(self, ref, value):
        ref = list(ref)
        entry = next((s for s in self.caps()["settings"] if s["ref"] == ref), None)
        if entry is None:
            raise ControlError("That setting doesn't exist on this model.")
        if entry["kind"] == "toggle":
            value = bool(value)
        elif entry["kind"] == "select":
            if value not in [o["value"] for o in entry["options"]]:
                raise ControlError("That isn't one of the allowed choices.")
        elif entry["kind"] == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not entry["min"] <= value <= entry["max"]:
                raise ControlError(f"Enter a number from {entry['min']} to {entry['max']}.")
        self._do("set", ref[0], ref[1], value)
        self._cache = (0.0, None)

    def reset_consumable(self, ref):
        ref = list(ref)
        act = next((a for a in self.caps()["actions"] if a["ref"] == ref and a["label"].lower().startswith("reset")), None)
        if act is None:
            raise ControlError("That isn't a consumable reset.")
        self._do("action", ref[0], ref[1], [])
        self._cache = (0.0, None)
