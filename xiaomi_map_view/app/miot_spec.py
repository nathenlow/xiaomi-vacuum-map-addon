"""What a device can do, from its published MIoT spec (miot-spec.org).

The spec lists every service, property and action of a model. From it we build:
  * `props` / `acts` - the handful of properties/actions every vacuum screen needs (status, battery, pause ...),
  * `settings` - every writable property with a fixed set of choices, a range or a switch, ready to render,
  * `sensors`  - read-only values (consumable life, totals ...).
so any model works, and a new device needs no code, only its spec.
"""
import json
import os
import re

import requests

BASE = "https://miot-spec.org/miot-spec-v2"
TIMEOUT = 40

# (service type, property or action type) -> key used by the rest of the app. The first match wins, so for
# models with several services of one type (e.g. three brush services) the order in the spec decides.
KNOWN_PROPS = {
    ("vacuum", "status"): "status",
    ("vacuum", "fault"): "fault",
    ("vacuum", "mode"): "suction",
    ("vacuum", "sweep-type"): "sweep_type",
    ("battery", "battery-level"): "battery",
    ("battery", "charging-state"): "charging",
    ("speaker", "volume"): "volume",
    ("speaker", "mute"): "mute",
    ("custom", "water-level"): "water_level",
    ("custom", "clean-area"): "clean_area",
    ("custom", "clean-time"): "clean_time",
    ("custom", "total-clean-time"): "total_time",
    ("custom", "total-clean-areas"): "total_area",
    ("custom", "clean-counts"): "total_counts",
    ("custom", "forbid-mode"): "dnd",
    ("custom", "timing"): "timing",
    ("custom", "progress"): "progress",
}
KNOWN_ACTIONS = {
    ("vacuum", "start-sweep"): "start",
    ("vacuum", "stop-sweeping"): "stop",
    ("vacuum", "start-room-sweep"): "start_rooms",
    ("battery", "start-charge"): "dock",
    ("custom", "pause"): "pause",
    ("custom", "continue-sweep"): "resume",
    ("custom", "find-robot"): "find",
    ("custom", "start-dust"): "dust",
    ("sweep", "start-sweep"): "sweep",
}
# Settings the generic list should not show: they take structured text, or have a dedicated screen.
HIDDEN_SETTINGS = {"timing", "forbid-mode", "clean-path", "restricted-zone", "auto-area", "map-name", "app-state",
                   "audio", "voice-conf", "current-audio", "uid", "progress"}


def _short(urn):
    """urn:miot-spec-v2:property:battery-level:00000014:... -> battery-level"""
    parts = urn.split(":")
    return parts[3] if len(parts) > 3 else urn


def _title(name):
    return re.sub(r"[-_]+", " ", name).strip().capitalize()


def fetch_spec(model, cache_dir, session=None):
    """Return the spec JSON for a model, from the cache or from miot-spec.org (cached afterwards)."""
    path = os.path.join(cache_dir, f"{model}.spec.json")
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        pass
    http = session or requests
    listing = http.get(f"{BASE}/instances?status=all", timeout=TIMEOUT).json()["instances"]
    found = [i for i in listing if i["model"] == model]
    if not found:
        raise LookupError(f"miot-spec.org has no spec for {model}.")
    urn = max(found, key=lambda i: i["version"])["type"]
    spec = http.get(f"{BASE}/instance", params={"type": urn}, timeout=TIMEOUT).json()
    os.makedirs(cache_dir, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(spec, f)
    os.replace(tmp, path)
    return spec


def describe(spec):
    """Turn a raw spec into {known, settings, sensors, actions}. Property ids are [siid, piid]."""
    props, acts, settings, sensors, actions = {}, {}, [], [], []
    seen_services = {}
    for svc in spec.get("services", []):
        stype, siid = _short(svc["type"]), svc["iid"]
        n = seen_services[stype] = seen_services.get(stype, 0) + 1
        group = svc.get("description") or _title(stype)
        if n > 1:
            group = f"{group} {n}"
        for p in svc.get("properties", []):
            ptype, access = _short(p["type"]), p.get("access", [])
            ref = [siid, p["iid"]]
            key = KNOWN_PROPS.get((stype, ptype))
            if key and key not in props:
                props[key] = ref
            entry = {"ref": ref, "label": _title(ptype), "group": group, "format": p["format"],
                     "readable": "read" in access, "writable": "write" in access, "unit": p.get("unit")}
            if p.get("value-list"):
                entry["kind"] = "select"
                entry["options"] = [{"value": v["value"], "label": v.get("description") or str(v["value"])}
                                    for v in p["value-list"]]
            elif p["format"] == "bool":
                entry["kind"] = "toggle"
            elif p.get("value-range"):
                lo, hi, step = p["value-range"]
                entry.update(kind="number", min=lo, max=hi, step=step)
            else:
                entry["kind"] = "text"
            single_choice = entry["kind"] == "select" and len(entry["options"]) < 2
            if entry["writable"] and entry["readable"] and entry["kind"] != "text" and not single_choice \
                    and ptype not in HIDDEN_SETTINGS:
                settings.append(entry)
            elif entry["readable"] and ptype not in HIDDEN_SETTINGS and entry["kind"] in ("number", "select"):
                sensors.append(entry)
        for a in svc.get("actions", []):
            atype = _short(a["type"])
            ref = [siid, a["iid"]]
            key = KNOWN_ACTIONS.get((stype, atype))
            if key and key not in acts:
                acts[key] = ref
            actions.append({"ref": ref, "label": _title(atype), "group": group, "params": a.get("in", [])})
    return {"props": props, "acts": acts, "settings": settings, "sensors": sensors, "actions": actions}


def value_label(entry, value):
    """Human text for a value of a select setting (e.g. 3 -> 'Strong')."""
    for o in entry.get("options", []):
        if o["value"] == value:
            return o["label"]
    return str(value)
