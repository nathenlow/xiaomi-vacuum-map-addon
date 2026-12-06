"""Everything the app remembers, in one data folder (the add-on's /data, or ./output when run on a computer).

  account.json          the Xiaomi login session (tokens, never the password)         owner-only
  devices.json          the vacuums you added: token, IP address, nickname ...         owner-only
  devices/<did>/        that vacuum's saved map and map data
  specs/                cached MIoT specs, one file per model
"""
import json
import os
import threading

from custom_components.xiaomi_cloud_map_extractor.common.xiaomi_cloud_connector import XiaomiCloudConnector

ACCOUNT_FILE = "account.json"
DEVICES_FILE = "devices.json"
DEVICE_FIELDS = ("did", "uid", "name", "model", "token", "country", "api", "ip", "nickname")


def atomic_write(path, data, mode="w", private=False):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, mode) as f:
        f.write(data)
    os.replace(tmp, path)


class Store:
    def __init__(self, root):
        self.root = root
        self._lock = threading.Lock()
        os.makedirs(root, exist_ok=True)

    def _path(self, *parts):
        return os.path.join(self.root, *parts)

    # -- Xiaomi account -----------------------------------------------------------------------------------

    def save_account(self, c, country):
        """Keep the login session so later runs skip CAPTCHA and verification. Owner-only file: anyone who can
        read it can use your Xiaomi session until it expires."""
        data = {"country": country,
                "session": {"ssecurity": c._ssecurity, "userId": c._userId, "cUserId": c._cUserId,
                            "serviceToken": c._serviceToken, "passToken": c._passToken,
                            "agent": c._agent, "device_id": c._device_id}}
        with self._lock:
            atomic_write(self._path(ACCOUNT_FILE), json.dumps(data, indent=2), private=True)

    def has_account(self):
        return os.path.exists(self._path(ACCOUNT_FILE))

    def load_connector(self):
        """A connector that is already logged in from the saved session, plus its region; None if never signed in."""
        try:
            with open(self._path(ACCOUNT_FILE)) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        c = XiaomiCloudConnector("", "")
        s = data["session"]
        c._ssecurity, c._userId, c._cUserId = s["ssecurity"], s["userId"], s["cUserId"]
        c._serviceToken, c._agent, c._device_id = s["serviceToken"], s["agent"], s["device_id"]
        c._passToken = s.get("passToken")
        return c, data.get("country")

    # -- devices ------------------------------------------------------------------------------------------

    def devices(self):
        try:
            with open(self._path(DEVICES_FILE)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return []

    def get(self, did):
        return next((d for d in self.devices() if d["did"] == did), None)

    def upsert(self, entry):
        entry = {k: entry.get(k) for k in DEVICE_FIELDS}
        with self._lock:
            devices = [d for d in self.devices() if d["did"] != entry["did"]]
            old = self.get(entry["did"])
            if old:  # keep what the user set (IP, nickname) unless the new entry carries a value
                entry = {k: entry[k] if entry[k] not in (None, "") else old.get(k) for k in DEVICE_FIELDS}
            devices.append(entry)
            atomic_write(self._path(DEVICES_FILE), json.dumps(devices, indent=2), private=True)
        return entry

    def update(self, did, **changes):
        entry = self.get(did)
        if entry is None:
            return None
        entry.update({k: v for k, v in changes.items() if k in ("ip", "nickname")})
        return self.upsert(entry)

    def remove(self, did):
        with self._lock:
            kept = [d for d in self.devices() if d["did"] != did]
            atomic_write(self._path(DEVICES_FILE), json.dumps(kept, indent=2), private=True)

    def device_dir(self, did):
        path = self._path("devices", "".join(ch for ch in did if ch.isalnum() or ch in "._-"))
        os.makedirs(path, exist_ok=True)
        return path

    def spec_dir(self):
        return self._path("specs")
