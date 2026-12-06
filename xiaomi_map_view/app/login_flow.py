"""Xiaomi sign-in as a state machine, for use from a web page where there is no terminal.

Each call returns a dict the page can render:
  {"state": "captcha",     "image": "data:image/jpeg;base64,..."}
  {"state": "verify",      "kind": "Email" | "Phone"}
  {"state": "pick_device", "devices": [{"index", "name", "model", "country", "supported"}]}
  {"state": "done"}
  {"state": "error",       "message": "..."}
The password is kept in memory only while the sign-in is in progress, then cleared. It is never written to disk.
"""
import base64
import threading

import extract_map as em
from custom_components.xiaomi_cloud_map_extractor.common.xiaomi_cloud_connector import XiaomiCloudConnector
from custom_components.xiaomi_cloud_map_extractor.const import CONF_AVAILABLE_COUNTRIES

MAX_CAPTCHA_TRIES = 5


class LoginFlow:
    def __init__(self, out, entity=None, host=None):
        self.out, self.entity, self.host = out, entity, host
        self._lock = threading.Lock()
        self._c = None
        self._sent = None
        self._devices = []
        self._tries = 0

    # -- public steps -------------------------------------------------------------------------------------

    def start(self, username, password, country):
        with self._lock:
            self._reset()
            if not username or not password:
                return self._error("Enter your Xiaomi account and password.")
            if country and country not in CONF_AVAILABLE_COUNTRIES:
                return self._error("Unknown region.")
            self._country = country or None
            self._c = XiaomiCloudConnector(username.strip(), password)
            em.init_identity(self._c, self.out)
            if not self._c.login_step_1():
                return self._error("Could not reach account.xiaomi.com. Check the network of this device.")
            return self._advance(em._post_step2(self._c))

    def captcha(self, code):
        with self._lock:
            if self._c is None:
                return self._error("Start the sign-in first.")
            self._tries += 1
            if self._tries > MAX_CAPTCHA_TRIES:
                return self._error("Too many CAPTCHA attempts. Wait a few minutes and start again.")
            return self._advance(em._post_step2(self._c, (code or "").strip()))

    def verify(self, code):
        with self._lock:
            if self._c is None or self._sent is None:
                return self._error("Start the sign-in first.")
            err = em.submit_ticket(self._c, self._sent, (code or "").strip())
            if err:
                return {"state": "verify", "kind": self._sent["kind"], "message": err}
            self._sent = None
            return self._advance(em._relogin(self._c))

    def choose_device(self, index):
        with self._lock:
            return self._choose(index)

    # -- internals ----------------------------------------------------------------------------------------

    def _reset(self):
        if self._c is not None:
            self._c._password = ""
        self._c, self._sent, self._devices, self._tries = None, None, [], 0

    def _choose(self, index):
        try:
            country, dev = self._devices[int(index)]
        except (ValueError, IndexError, TypeError):
            return {"state": "pick_device", "message": "Pick a device from the list.", "devices": self._device_rows()}
        api = em.detect_api(dev["model"], None)
        if api not in em.DEVICE_CLASSES:
            return {"state": "pick_device", "message": f"{dev['model']} isn't a supported vacuum.",
                    "devices": self._device_rows()}
        em.save_session(self._c, self.out, country, dev, api, self.host, self.entity)
        self._reset()
        return {"state": "done"}

    def _device_rows(self):
        return [{"index": i, "name": d.get("name"), "model": d["model"], "country": country,
                 "supported": em.detect_api(d["model"], None) in em.DEVICE_CLASSES}
                for i, (country, d) in enumerate(self._devices)]

    def _error(self, message):
        self._reset()
        return {"state": "error", "message": message}

    def _advance(self, j):
        c = self._c
        if "ssecurity" in j and len(str(j["ssecurity"])) > 4:
            c._ssecurity, c._userId, c._cUserId = j["ssecurity"], j["userId"], j["cUserId"]
            c._passToken, c._location, c._code = j["passToken"], j["location"], j["code"]
            if not c.login_step_3():
                return self._error("Xiaomi accepted the login but didn't return a session. Try again.")
            c._password = ""
            return self._list_devices()
        if j.get("notificationUrl"):
            sent = em.send_ticket(c, j["notificationUrl"])
            if "error" in sent:
                return self._error(sent["error"])
            self._sent = sent
            return {"state": "verify", "kind": sent["kind"]}
        if j.get("captchaUrl"):
            url = j["captchaUrl"]
            url = url if url.startswith("http") else em._ID_BASE + url
            img = c._session.get(url, headers={"User-Agent": c._agent}, timeout=10)
            mime = img.headers.get("Content-Type", "image/jpeg").split(";")[0]
            msg = "That CAPTCHA wasn't accepted, try this one." if self._tries else None
            return {"state": "captcha", "message": msg,
                    "image": f"data:{mime};base64,{base64.b64encode(img.content).decode()}"}
        if j.get("code") == 70016:
            return self._error("Xiaomi says the account or password is wrong.")
        safe = {k: j[k] for k in ("code", "desc") if k in j}
        return self._error(f"Unexpected response from Xiaomi: {safe}")

    def _list_devices(self):
        c = self._c
        found = []
        for country in ([self._country] if self._country else CONF_AVAILABLE_COUNTRIES):
            data = c.get_devices(country)
            for d in (data or {}).get("result", {}).get("list", []):
                found.append((country, d))
        if not found:
            return self._error("Signed in, but no devices were found. Is the region right?")
        self._devices = found
        rows = self._device_rows()
        supported = [r for r in rows if r["supported"]]
        if len(supported) == 1:  # nothing to choose
            return self._choose(supported[0]["index"])
        return {"state": "pick_device", "devices": rows}
