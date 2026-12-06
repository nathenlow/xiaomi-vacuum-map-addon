#!/usr/bin/env python3
"""Extract your vacuum's map from the Xiaomi cloud and write static Home Assistant config.

Uses the parsing code from PiotrMachowski's Xiaomi Cloud Map Extractor (vendored in
custom_components/). Produces, in the output directory:

  map.png                  rendered map image (copy to HA's /config/www/)
  map_raw.*                raw map file as downloaded (for offline re-parsing)
  map_data.json            calibration points, rooms, charger, zones, walls ...
  vacuum_map_card.yaml     static config for lovelace-xiaomi-vacuum-map-card

Credentials are prompted for (password hidden) or read from XIAOMI_USERNAME /
XIAOMI_PASSWORD. They are never written to disk.
"""
from PIL import Image, ImageFilter
import argparse
import getpass
import hashlib
import io
import json
import logging
import os
import sys
import threading
import time


from custom_components.xiaomi_cloud_map_extractor.common.xiaomi_cloud_connector import XiaomiCloudConnector
from custom_components.xiaomi_cloud_map_extractor.const import *
from custom_components.xiaomi_cloud_map_extractor.dreame.vacuum import DreameVacuum
from custom_components.xiaomi_cloud_map_extractor.roidmi.image_handler import ImageHandlerRoidmi as RoidmiImageHandler
from custom_components.xiaomi_cloud_map_extractor.roidmi.vacuum import RoidmiVacuum
from custom_components.xiaomi_cloud_map_extractor.viomi.vacuum import ViomiVacuum
from custom_components.xiaomi_cloud_map_extractor.xiaomi.vacuum import XiaomiVacuum

DEVICE_CLASSES = {
    CONF_AVAILABLE_API_XIAOMI: XiaomiVacuum,
    CONF_AVAILABLE_API_VIOMI: ViomiVacuum,
    CONF_AVAILABLE_API_ROIDMI: RoidmiVacuum,
    CONF_AVAILABLE_API_DREAME: DreameVacuum,
}

_PARSE_LOCK = threading.Lock()

IMAGE_CONFIG = {
    CONF_SCALE: 1,
    CONF_ROTATE: 0,
    CONF_TRIM: {CONF_LEFT: 0, CONF_RIGHT: 0, CONF_TOP: 0, CONF_BOTTOM: 0},
}

# A light, Mi Home-like palette. Outside and unknown areas are transparent so the page background shows through.
_ROOM_PALETTE = [(255, 214, 153), (170, 205, 245), (245, 178, 178), (163, 222, 190), (205, 190, 245), (252, 233, 150),
                 (150, 226, 226), (245, 185, 215), (200, 222, 150), (255, 196, 160), (160, 190, 235), (190, 235, 210),
                 (225, 200, 245), (250, 220, 170), (170, 220, 240), (240, 200, 200)]
COLORS = {
    COLOR_MAP_OUTSIDE: (0, 0, 0, 0),
    COLOR_UNKNOWN: (0, 0, 0, 0),
    COLOR_MAP_WALL_V2: (96, 102, 118, 255),
    COLOR_PATH: (255, 255, 255, 190),
    **{f"{COLOR_ROOM_PREFIX}{i}": c + (255,) for i, c in enumerate(_ROOM_PALETTE)},
}
UPSCALE = 5        # the raw map is tiny; smooth upscaling makes room edges and walls look clean
PAD = 8            # transparent margin kept around the map, in raw pixels

SIZES = {
    CONF_SIZE_VACUUM_RADIUS: 6,
    CONF_SIZE_PATH_WIDTH: 1,
    CONF_SIZE_MOP_PATH_WIDTH: 6,
    CONF_SIZE_IGNORED_OBSTACLE_RADIUS: 3,
    CONF_SIZE_IGNORED_OBSTACLE_WITH_PHOTO_RADIUS: 3,
    CONF_SIZE_OBSTACLE_RADIUS: 3,
    CONF_SIZE_OBSTACLE_WITH_PHOTO_RADIUS: 3,
    CONF_SIZE_CHARGER_RADIUS: 6,
}


def _post_step2(c, captcha=None):
    params = {"sid": "xiaomiio", "hash": hashlib.md5(c._password.encode()).hexdigest().upper(),
              "callback": "https://sts.api.io.mi.com/sts", "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
              "user": c._username, "_sign": c._sign, "_json": "true"}
    if captcha:
        params["captCode"] = captcha
    resp = c._session.post("https://account.xiaomi.com/pass/serviceLoginAuth2",
                           headers={"User-Agent": c._agent, "Content-Type": "application/x-www-form-urlencoded"},
                           params=params, timeout=10)
    return c.to_json(resp.text)


def _relogin(c):
    """After verification Xiaomi may answer step 1 with a finished login (ssecurity) instead of a _sign."""
    r = c._session.get("https://account.xiaomi.com/pass/serviceLogin?sid=xiaomiio&_json=true",
                       headers={"User-Agent": c._agent, "Content-Type": "application/x-www-form-urlencoded"},
                       cookies={"userId": c._username}, timeout=10)
    j = c.to_json(r.text)
    if "ssecurity" in j and len(str(j["ssecurity"])) > 4:
        return j
    if "_sign" in j:
        c._sign = j["_sign"]
        return _post_step2(c)
    print(f"Unexpected response after verification: { {k: j[k] for k in ('code', 'desc', 'result') if k in j} }")
    return {}


_ID_BASE = "https://account.xiaomi.com"


def send_ticket(c, notification_url):
    """Ask Xiaomi to send the SMS/email verification code (phone preferred).
    Returns {"kind", "flag"} when a code was sent, or {"error": reason}."""
    from urllib.parse import urlparse, parse_qs
    hdr = {"User-Agent": c._agent, "Content-Type": "application/x-www-form-urlencoded"}
    try:
        context = parse_qs(urlparse(notification_url).query)["context"][0]
        r = c._session.get(f"{_ID_BASE}/identity/list", headers=hdr, timeout=10,
                           params={"sid": "xiaomiio", "context": context, "_locale": "en_US"})
        options = c.to_json(r.text).get("options", [])
        flag = 4 if 4 in options else 8 if 8 in options else None
        if flag is None:
            return {"error": "Xiaomi offers no phone or email code for this account."}
        kind = {4: "Phone", 8: "Email"}[flag]
        ick = c._session.cookies.get("ick", "")
        r = c._session.post(f"{_ID_BASE}/identity/auth/send{kind}Ticket", headers=hdr, timeout=10,
                            params={"_dc": str(int(time.time() * 1000))},
                            data={"retry": "0", "icode": "", "_json": "true", "ick": ick})
        res = c.to_json(r.text)
        if res.get("code") != 0:
            return {"error": f"Xiaomi refused to send the {kind.lower()} code: {res.get('code')} {res.get('desc', '')}"}
        return {"kind": kind, "flag": flag}
    except Exception as exc:
        return {"error": f"Verification failed ({exc})."}


def submit_ticket(c, sent, ticket):
    """Submit the code for a send_ticket() result. Returns None on success, else an error message."""
    hdr = {"User-Agent": c._agent, "Content-Type": "application/x-www-form-urlencoded"}
    try:
        r = c._session.post(f"{_ID_BASE}/identity/auth/verify{sent['kind']}", headers=hdr, timeout=10,
                            params={"_flag": sent["flag"], "_json": "true"},
                            data={"_flag": sent["flag"], "ticket": ticket, "trust": "true", "_json": "true"})
        res = c.to_json(r.text)
        if res.get("code") != 0:
            return f"Code rejected: {res.get('code')} {res.get('desc', '')}"
        if res.get("location"):
            c._session.get(res["location"], headers=hdr, timeout=10)
        return None
    except Exception as exc:
        return f"Verification failed ({exc})."


def verify_in_terminal(c, notification_url):
    """Request the SMS/email code and submit it from the terminal, in the same session."""
    sent = send_ticket(c, notification_url)
    if "error" in sent:
        print(sent["error"])
        return False
    err = submit_ticket(c, sent, input(f"Enter the code sent to your {sent['kind'].lower()}: ").strip())
    if err:
        print(err)
    return err is None


def init_identity(c, out_dir):
    """Reuse the same device identity across runs, otherwise Xiaomi sees a new unverified device every
    time and asks for verification again. (Not secret: random IDs only.)"""
    os.makedirs(out_dir, exist_ok=True)
    ident_path = os.path.join(out_dir, "device_identity.json")
    try:
        with open(ident_path) as f:
            ident = json.load(f)
    except (OSError, ValueError):
        ident = {"agent": c._agent, "device_id": c._device_id}
        with open(ident_path, "w") as f:
            json.dump(ident, f)
    c._agent, c._device_id = ident["agent"], ident["device_id"]
    for domain in ("mi.com", "xiaomi.com"):
        c._session.cookies.set("sdkVersion", "accountsdk-18.8.15", domain=domain)
        c._session.cookies.set("deviceId", c._device_id, domain=domain)


def login_with_captcha(c, out_dir):
    """Normal login; if Xiaomi demands a CAPTCHA, save it as an image and ask the user to type it."""
    init_identity(c, out_dir)
    if not c.login_step_1():
        return False
    j = _post_step2(c)
    for _ in range(5):
        if "ssecurity" in j and len(str(j["ssecurity"])) > 4:
            c._ssecurity, c._userId, c._cUserId = j["ssecurity"], j["userId"], j["cUserId"]
            c._passToken, c._location, c._code = j["passToken"], j["location"], j["code"]
            return c.login_step_3()
        if "notificationUrl" in j:
            if not verify_in_terminal(c, j["notificationUrl"]):
                print("\nCouldn't verify from the terminal. Open this URL in your browser (same network),")
                print("complete the code check, then come back here:\n" + j["notificationUrl"])
                input("\nPress Enter once verified in the browser... ")
            j = _relogin(c)
            continue
        if not j.get("captchaUrl"):
            print(f"Unexpected login response: { {k: j[k] for k in ('code', 'result', 'desc') if k in j} }")
            return False
        url = j["captchaUrl"]
        url = url if url.startswith("http") else "https://account.xiaomi.com" + url
        img = c._session.get(url, headers={"User-Agent": c._agent}, timeout=10)
        path = os.path.abspath(os.path.join(out_dir, "captcha.png"))
        with open(path, "wb") as f:
            f.write(img.content)
        print(f"Xiaomi wants a CAPTCHA. Image saved to {path}")
        if sys.platform == "darwin":
            os.system(f'open "{path}"')
        code = input("Type the characters shown: ").strip()
        j = _post_step2(c, code)
    return False


def explain_login_failure(connector):
    """Re-run the login steps and report which one failed and what Xiaomi said (no secrets printed)."""
    connector.login_step_1()
    if not connector._sign:
        return "Step 1 failed: could not reach account.xiaomi.com (network/VPN/proxy?)."
    import requests
    resp = connector._session.post(
        "https://account.xiaomi.com/pass/serviceLoginAuth2",
        headers={"User-Agent": connector._agent, "Content-Type": "application/x-www-form-urlencoded"},
        params={"sid": "xiaomiio", "hash": __import__("hashlib").md5(connector._password.encode()).hexdigest().upper(),
                "callback": "https://sts.api.io.mi.com/sts", "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
                "user": connector._username, "_sign": connector._sign, "_json": "true"},
        timeout=10)
    try:
        j = connector.to_json(resp.text)
    except Exception:
        return f"Step 2: HTTP {resp.status_code}, unparseable response."
    safe = {k: j[k] for k in ("code", "result", "desc", "description", "captchaUrl", "notificationUrl") if k in j}
    hint = ""
    if "captchaUrl" in j:
        hint = "\nXiaomi wants a CAPTCHA, which this script can't solve. Log in at account.xiaomi.com from this same network first, then retry."
    elif j.get("code") == 70016:
        hint = "\nXiaomi says the username or password is wrong (try your numeric Xiaomi ID or email/phone exactly as on account.xiaomi.com)."
    return f"Step 2 response: {safe}{hint}"


def detect_api(model, forced):
    if forced:
        return forced
    if model in API_EXCEPTIONS:
        return API_EXCEPTIONS[model]
    for api, prefixes in AVAILABLE_APIS.items():
        if any(model.startswith(p) for p in prefixes):
            return api
    return None


def get_map_name(device, host, token):
    """Roborock-style devices ask the vacuum (on the LAN) which map file is current."""
    if not device.should_get_map_from_vacuum():
        return "0"
    if not host:
        sys.exit("This vacuum needs --host (its LAN IP) to look up the current map name.")
    try:
        from miio import RoborockVacuum
    except ImportError:
        from miio import Vacuum as RoborockVacuum
    vac = RoborockVacuum(host, token)
    for _ in range(10):
        name = vac.map()[0]
        if name != "retry":
            return name
    sys.exit("Vacuum kept answering 'retry' for the map name; try again in a minute.")


def pick_device(connector, country):
    devices = []
    for c in ([country] if country else CONF_AVAILABLE_COUNTRIES):
        data = connector.get_devices(c)
        if not data:
            continue
        for d in data["result"]["list"]:
            devices.append((c, d))
    if not devices:
        sys.exit("No devices found on this account (wrong country/region?).")
    if len(devices) == 1:
        return devices[0]
    print("Devices on this account:")
    for i, (c, d) in enumerate(devices):
        print(f"  [{i}] {d.get('name')}  model={d['model']}  region={c}")
    return devices[int(input("Pick a device number: "))]


def to_plain(obj):
    if hasattr(obj, "as_dict"):
        return to_plain(obj.as_dict())
    if isinstance(obj, dict):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "x") and hasattr(obj, "y"):
        return {"x": obj.x, "y": obj.y}
    return obj


def _roidmi_info(raw_path):
    """The cloud map file ends with a JSON blob (after a 0x7F 0x7B marker) holding map id, position, current room."""
    import gzip
    try:
        raw = gzip.decompress(open(raw_path, "rb").read())
        return json.loads(raw[raw.find(bytes([127, 123])) + 1:])
    except (OSError, ValueError):
        return {}


def roidmi_map_id(raw_path):
    return _roidmi_info(raw_path).get("mapId")


def roidmi_run_info(raw_path):
    """What the map says about the current cleaning run: the room being cleaned now, the rooms in this run
    (the `autolayer` entries of `area`; the others are no-go zones), and the vacuum position."""
    info = _roidmi_info(raw_path)
    return {
        "current_room": info.get("CurrentCleanRegionId") or None,
        "run_rooms": [a["id"] for a in info.get("area", []) if a.get("mode") == "autolayer"],
        "vacuum": {"x": info["posX"], "y": info["posY"]} if "posX" in info and "posY" in info else None,
    }


def build_card_yaml(entity, calibration, rooms, map_id=None):
    """Card config for al-one/hass-xiaomi-miot and a Roidmi V60: MIoT service 14 / action 1
    ("start-sweep") with params [sweep-mode, '{"mapId": ..., "segmentId": [...]}']; mode 2 = rooms, 1 = whole house."""
    selections = []
    for r in rooms:
        x0, x1 = sorted((round(r["x0"]), round(r["x1"])))
        y0, y1 = sorted((round(r["y0"]), round(r["y1"])))
        cx = round(r["x"]) if r["x"] is not None else (x0 + x1) // 2
        cy = round(r["y"]) if r["y"] is not None else (y0 + y1) // 2
        selections.append({
            "id": r["id"],
            "outline": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
            "label": {"text": r["name"].strip(), "x": cx, "y": cy, "offset_y": 35},
            "icon": {"name": "mdi:broom", "x": cx, "y": cy},
        })

    def sweep(mode, segments):
        # A string param holding JSON: the inner quotes are escaped, and `|[[jsonify]]` makes the card parse it.
        info = '{\\"mapId\\": %s, \\"segmentId\\": [ %s ]}' % (map_id, segments)
        return {"service": "xiaomi_miot.call_action",
                "service_data": {"entity_id": "[[entity_id]]", "siid": 14, "aiid": 1,
                                 "params": '[ %d, "%s" ]|[[jsonify]]' % (mode, info)}}

    card = {
        "type": "custom:xiaomi-vacuum-map-card",
        "entity": entity,
        "vacuum_platform": "al-one/hass-xiaomi-miot",
        "map_source": {"image": "/local/vacuum_map.png"},
        "calibration_source": {"calibration_points": calibration},
        "map_modes": [{
            "template": "vacuum_clean_segment",
            "max_selections": max(len(selections), 1),
            "repeats_type": "NONE",
            "service_call_schema": sweep(2, "[[selection_unwrapped]]"),
            "predefined_selections": selections,
        }],
    }
    if map_id is not None:
        card["icons"] = [{
            "icon": "mdi:home-floor-0",
            "tooltip": "Clean the whole house",
            "tap_action": {"action": "call-service", "service": "xiaomi_miot.call_action",
                           "service_data": {"entity_id": entity, "siid": 14, "aiid": 1,
                                            "params": [1, json.dumps({"mapId": map_id, "segmentId": []})]}},
        }]
    # JSON is valid YAML, and its quoted keys matter: HA's YAML 1.1 parser reads a bare `y:` as `true`.
    return json.dumps(card, indent=2, ensure_ascii=False) + "\n"


from store import Store, atomic_write as _atomic_write


def make_device(connector, entry):
    """The map-downloading object for a saved device entry (see store.py)."""
    return DEVICE_CLASSES[entry["api"]](connector, entry["country"], entry["uid"], entry["did"], entry["model"])


def renew_session(store):
    """Get a fresh service token from the long-lived passToken, like the Xiaomi app does: no password,
    no CAPTCHA. Returns True if the saved session was renewed."""
    loaded = store.load_connector()
    if loaded is None or not loaded[0]._passToken:
        return False
    c, country = loaded
    for domain in ("mi.com", "xiaomi.com"):
        c._session.cookies.set("deviceId", c._device_id, domain=domain)
    try:
        r = c._session.get("https://account.xiaomi.com/pass/serviceLogin?sid=xiaomiio&_json=true",
                           headers={"User-Agent": c._agent},
                           cookies={"userId": str(c._userId), "passToken": c._passToken, "deviceId": c._device_id},
                           timeout=10)
        j = c.to_json(r.text)
    except Exception:
        return False
    if not (j.get("ssecurity") and j.get("location")):
        return False
    c._ssecurity, c._location = j["ssecurity"], j["location"]
    c._passToken = j.get("passToken") or c._passToken
    if not c.login_step_3():
        return False
    store.save_account(c, country)
    return True


def fetch_map(device, out, host, token, map_name=None):
    """Download and parse the current map. Returns (map_data, map_name); raises RuntimeError with a reason."""
    candidates = [map_name] if map_name else (
        [get_map_name(device, host, token)] if device.should_get_map_from_vacuum() else ["0", "1", "2", "3"])
    for name in candidates:
        if device.get_map_url(name) is None:
            continue
        # The vacuum and charger are drawn by the page, crisply, so they are left out of the raster.
        drawables = [d for d in CONF_AVAILABLE_DRAWABLES[1:] if d not in (DRAWABLE_VACUUM_POSITION, DRAWABLE_CHARGER)]
        with _PARSE_LOCK:       # the room mask is shared state in the parser, so parse one map at a time
            RoidmiImageHandler.last_mask = None
            map_data, _ = device.get_map(name, dict(COLORS), drawables, [], SIZES, IMAGE_CONFIG, out)
            if map_data is not None:
                map_data.room_mask = RoidmiImageHandler.last_mask
        if map_data is not None:
            if map_data.image.is_empty:
                raise RuntimeError("The map is empty (has the vacuum finished a mapping run?).")
            return map_data, name
    raise RuntimeError("Could not download the map. The Xiaomi session may have expired (re-run extract_map.py), "
                       "or the cloud has no map file yet.")


def _smooth_upscale(image, factor):
    """Blow the tiny raw map up without the usual blur: enlarge with hard pixels, round them off with a small blur in
    premultiplied colour (so transparent edges don't darken), then sharpen the edges back up."""
    big = image.resize((image.width * factor, image.height * factor), resample=Image.NEAREST).convert("RGBa")
    big = big.filter(ImageFilter.GaussianBlur(radius=factor * 0.28)).convert("RGBA")
    alpha = big.getchannel("A").point(lambda a: 0 if a < 110 else 255)
    big.putalpha(alpha.filter(ImageFilter.GaussianBlur(radius=0.8)))
    rgb = big.convert("RGB").filter(ImageFilter.UnsharpMask(radius=factor * 0.5, percent=110, threshold=2))
    rgb.putalpha(big.getchannel("A"))
    return rgb


def tidy_image(image, mask, calibration):
    """Crop to the map's content and upscale smoothly. The room mask gets the same crop and scale, and the
    calibration points are moved to match, so everything still lines up."""
    # Opening on the alpha channel erases isolated specks and hair-thin stray lines outside the rooms.
    alpha = image.getchannel("A").filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))
    image = image.copy()
    image.putalpha(alpha)
    box = alpha.getbbox()
    if box:
        l, t = max(box[0] - PAD, 0), max(box[1] - PAD, 0)
        r, b = min(box[2] + PAD, image.width), min(box[3] + PAD, image.height)
    else:
        l, t, r, b = 0, 0, image.width, image.height
    image = _smooth_upscale(image.crop((l, t, r, b)), UPSCALE)
    if mask is not None:
        mask = mask.crop((l, t, r, b)).resize(image.size, resample=Image.NEAREST)
    if calibration:
        calibration = [{"vacuum": p["vacuum"], "map": {"x": (p["map"]["x"] - l) * UPSCALE, "y": (p["map"]["y"] - t) * UPSCALE}}
                       for p in calibration]
    return image, mask, calibration


def write_outputs(map_data, map_name, model, api, out, entity):
    """Write map.png, map_data.json and the card config. Each file is replaced atomically so a web
    server reading them at the same moment never sees a half-written file."""
    calibration = map_data.calibration()
    image, mask, calibration = tidy_image(map_data.image.data, getattr(map_data, "room_mask", None), calibration)
    for name, img in (("map.png", image), ("rooms.png", mask)):
        if img is None:
            continue
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        _atomic_write(os.path.join(out, name), buf.getvalue(), mode="wb")
    rooms = []
    for num, room in (map_data.rooms or {}).items():
        rooms.append({"id": num, "name": room.name or f"Room {num}",
                      "x": room.pos_x, "y": room.pos_y,
                      "x0": room.x0, "y0": room.y0, "x1": room.x1, "y1": room.y1})
    raw_path = os.path.join(out, f"map_data_{model}.gz")
    map_id = roidmi_map_id(raw_path) if api == CONF_AVAILABLE_API_ROIDMI else None
    run = roidmi_run_info(raw_path) if api == CONF_AVAILABLE_API_ROIDMI else {}
    data = {
        "model": model,
        "map_name": map_name,
        "map_id": map_id,
        "fetched_at": int(time.time()),
        **run,
        "calibration_points": calibration,
        "rooms": rooms,
        "charger": to_plain(map_data.charger),
        "zones": to_plain(map_data.zones),
        "no_go_areas": to_plain(map_data.no_go_areas),
        "no_mopping_areas": to_plain(map_data.no_mopping_areas),
        "walls": to_plain(map_data.walls),
    }
    _atomic_write(os.path.join(out, "map_data.json"), json.dumps(data, indent=2))
    _atomic_write(os.path.join(out, "vacuum_map_card.yaml"), build_card_yaml(entity, calibration, rooms, map_id))
    return data


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--username", default=os.environ.get("XIAOMI_USERNAME"))
    ap.add_argument("--country", choices=CONF_AVAILABLE_COUNTRIES, help="Xiaomi cloud region (default: search all)")
    ap.add_argument("--host", help="Vacuum LAN IP (only required for Roborock-style models)")
    ap.add_argument("--entity", default="vacuum.my_vacuum", help="HA vacuum entity id for the card YAML")
    ap.add_argument("--map-name", help="Cloud map file name to fetch (default: auto)")
    ap.add_argument("--force-api", choices=CONF_AVAILABLE_APIS, help="Override model->parser detection")
    ap.add_argument("--out", default="output")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)

    username = args.username or input("Xiaomi account (email/phone/ID): ")
    password = os.environ.get("XIAOMI_PASSWORD") or getpass.getpass("Xiaomi password: ")

    connector = XiaomiCloudConnector(username, password)
    logged_in = login_with_captcha(connector, args.out)
    if logged_in is None:
        sys.exit(f"Xiaomi requires extra verification. Open this URL in a browser on the same "
                 f"network/public IP as this machine, complete it, then re-run:\n{connector.two_factor_auth_url}")
    if not logged_in:
        sys.exit("Login failed.\n" + explain_login_failure(connector))

    country, dev = pick_device(connector, args.country)
    model = dev["model"]
    api = detect_api(model, args.force_api)
    print(f"Device: {dev.get('name')} ({model}), region {country}, parser: {api}")
    if api not in DEVICE_CLASSES:
        sys.exit(f"Model {model} isn't supported by the extractor; try --force-api.")

    store = Store(args.out)
    store.save_account(connector, country)
    entry = store.upsert({"did": dev["did"], "uid": dev["uid"], "name": dev.get("name"), "model": model,
                          "token": dev["token"], "country": country, "api": api,
                          "ip": args.host or dev.get("localip")})
    out = store.device_dir(entry["did"])
    try:
        map_data, map_name = fetch_map(make_device(connector, entry), out, entry["ip"], entry["token"], args.map_name)
    except RuntimeError as exc:
        sys.exit(str(exc))
    data = write_outputs(map_data, map_name, model, api, out, args.entity)

    print(f"\nWrote map.png, map_data.json, vacuum_map_card.yaml to {out}/")
    print(f"Rooms found: {len(data['rooms'])}; calibration points: {len(data['calibration_points'])}")
    print(f"Login session saved to {args.out} (owner-only). Start the live view with: python serve_map.py")


if __name__ == "__main__":
    main()
