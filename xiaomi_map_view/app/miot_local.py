"""Talk to a vacuum on the local network with the miIO protocol (UDP port 54321), speaking MIoT.

Every Xiaomi device with a "token" answers this protocol, so the same client works for any number of devices.
Packet layout, all big-endian:
  magic 0x2131 | total length | 4 zero bytes | device id | device timestamp | 16-byte checksum | encrypted payload
The payload is JSON, encrypted with AES-128-CBC. key = md5(token), iv = md5(key + token), and
checksum = md5(first 16 header bytes + token + encrypted payload).
"""
import hashlib
import json
import socket
import struct
import threading
import time

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

PORT = 54321
HELLO = bytes.fromhex("21310020") + b"\xff" * 28
MAX_PROPS_PER_CALL = 12  # devices drop bigger get_properties batches


class MiotError(Exception):
    """The device did not answer, rejected the token, or reported an error code."""


class MiotLocal:
    def __init__(self, ip, token, port=PORT, timeout=3.0, retries=2):
        if len(token) != 32:
            raise MiotError("The device token must be 32 hex characters.")
        self.ip, self.port, self.timeout, self.retries = ip, port, timeout, retries
        self._token = bytes.fromhex(token)
        key = hashlib.md5(self._token).digest()
        self._key, self._iv = key, hashlib.md5(key + self._token).digest()
        self._lock = threading.Lock()
        self._device_id = b"\x00" * 4
        self._device_ts = 0
        self._ts_at = 0.0
        self._next_id = int(time.time()) % 100000

    # -- low level ----------------------------------------------------------------------------------------

    def _roundtrip(self, sock, packet):
        sock.sendto(packet, (self.ip, self.port))
        data, _ = sock.recvfrom(4096)
        return data

    def _handshake(self, sock):
        data = self._roundtrip(sock, HELLO)
        if len(data) < 32 or data[:2] != b"\x21\x31":
            raise MiotError("Unexpected answer to the handshake.")
        self._device_id = data[8:12]
        self._device_ts = struct.unpack(">I", data[12:16])[0]
        self._ts_at = time.monotonic()

    def _encrypt(self, payload):
        enc = AES.new(self._key, AES.MODE_CBC, self._iv).encrypt(pad(payload, 16))
        ts = self._device_ts + int(time.monotonic() - self._ts_at) + 1
        head = b"\x21\x31" + struct.pack(">H", 32 + len(enc)) + b"\x00" * 4 + self._device_id + struct.pack(">I", ts)
        return head + hashlib.md5(head + self._token + enc).digest() + enc

    def _decrypt(self, data):
        if len(data) < 32:
            raise MiotError("Answer too short.")
        head, checksum, enc = data[:16], data[16:32], data[32:]
        if not enc:
            raise MiotError("Empty answer.")
        if hashlib.md5(head + self._token + enc).digest() != checksum:
            raise MiotError("Checksum mismatch: the token is probably wrong.")
        return unpad(AES.new(self._key, AES.MODE_CBC, self._iv).decrypt(enc), 16).rstrip(b"\x00")

    def call(self, method, params):
        """Send one JSON-RPC style command and return its `result`."""
        with self._lock:
            last = None
            for _ in range(self.retries + 1):
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.settimeout(self.timeout)
                try:
                    self._handshake(sock)
                    self._next_id += 1
                    body = json.dumps({"id": self._next_id, "method": method, "params": params},
                                      separators=(",", ":")).encode()
                    reply = json.loads(self._decrypt(self._roundtrip(sock, self._encrypt(body))))
                    if "error" in reply:
                        raise MiotError(f"Device error: {reply['error']}")
                    return reply.get("result")
                except (socket.timeout, OSError) as exc:
                    last = MiotError(f"No answer from {self.ip}. Check the IP address and token, and that the vacuum is online "
                                     f"on the same network ({exc or 'timeout'}).")
                except MiotError as exc:
                    if "token" in str(exc):
                        raise
                    last = exc
                finally:
                    sock.close()
            raise last

    # -- MIoT ---------------------------------------------------------------------------------------------

    def get(self, props):
        """props: [(siid, piid), ...] -> {(siid, piid): value}. Properties the device refuses are left out."""
        out = {}
        for i in range(0, len(props), MAX_PROPS_PER_CALL):
            chunk = props[i:i + MAX_PROPS_PER_CALL]
            result = self.call("get_properties", [{"did": f"{s}-{p}", "siid": s, "piid": p} for s, p in chunk])
            for item in result or []:
                if item.get("code") == 0 and "value" in item:
                    out[(item["siid"], item["piid"])] = item["value"]
        return out

    def set(self, siid, piid, value):
        result = self.call("set_properties", [{"did": f"{siid}-{piid}", "siid": siid, "piid": piid, "value": value}])
        code = (result or [{}])[0].get("code")
        if code not in (0, 1):  # 1 = accepted, applied asynchronously
            raise MiotError(f"The device rejected the setting (code {code}).")

    def action(self, siid, aiid, params=None):
        result = self.call("action", {"did": f"call-{siid}-{aiid}", "siid": siid, "aiid": aiid, "in": params or []})
        code = (result or {}).get("code")
        if code not in (0, 1):
            raise MiotError(f"The device rejected the command (code {code}).")
        return (result or {}).get("out", [])
