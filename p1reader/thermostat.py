#!/usr/bin/env python3
"""Read a HomeKit thermostat, such as the Honeywell T6, over the local network.

Pair once, while the thermostat shows a HomeKit code on its display:

    python3 thermostat.py pair Tstat-XXXXXX.local

The pairing is saved in ~/.p1reader/thermostat.json. After that, app.py reads
the room temperature, the target temperature and whether it is heating.
`python3 thermostat.py unpair` removes the pairing again.

Needs the Python package `cryptography` (pip install cryptography). The rest of
the app works without it.
"""
import hashlib
import hmac
import json
import os
import secrets
import socket
import struct
import sys
import threading
import time
import uuid
from pathlib import Path

try:
    from cryptography.exceptions import InvalidSignature, InvalidTag
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
    AVAILABLE = True
except ImportError:  # the dashboard works without a thermostat
    AVAILABLE = False

PAIRING_FILE = Path.home() / ".p1reader" / "thermostat.json"

# HomeKit service and characteristic types (short form of the Apple UUIDs)
THERMOSTAT = "4A"
CHARACTERISTICS = {
    "11": "temp",       # current temperature, °C
    "35": "target",     # target temperature, °C
    "F": "state",       # current heating/cooling state: 0 off, 1 heating, 2 cooling
    "33": "mode",       # target mode: 0 off, 1 heat, 2 cool, 3 auto
    "10": "humidity",   # current relative humidity, %
}

# TLV8 types
METHOD, IDENTIFIER, SALT, PUBLIC_KEY, PROOF, ENCRYPTED_DATA, STATE, ERROR, SIGNATURE = 0, 1, 2, 3, 4, 5, 6, 7, 10
ERRORS = {
    2: "the code was wrong",
    3: "the thermostat asks to wait before trying again",
    4: "the thermostat cannot take more pairings",
    5: "there were too many attempts; reset HomeKit on the thermostat and try again",
    6: "the thermostat is not in pairing mode, or is still paired with Apple Home",
}

# SRP group 3072 from RFC 5054, as HomeKit uses it
N = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AAAC42DAD33170D04507A33A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864D87602733EC86A64521F2B18177B200C"
    "BBE117577A615D6C770988C0BAD946E208E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF", 16)
G = 5


class HomeKitError(Exception):
    pass


# ----- small building blocks -----

def tlv_encode(*items):
    out = bytearray()
    for kind, value in items:
        if isinstance(value, int):
            value = bytes([value])
        if not value:
            out += bytes([kind, 0])
        for i in range(0, len(value), 255):  # longer values are split in parts of 255
            part = value[i:i + 255]
            out += bytes([kind, len(part)]) + part
    return bytes(out)


def tlv_decode(data):
    items, i, last = {}, 0, None
    while i + 2 <= len(data):
        kind, length = data[i], data[i + 1]
        value = data[i + 2:i + 2 + length]
        if kind == last:  # a continued part of the previous value
            items[kind] += value
        else:
            items[kind] = value
        last, i = kind, i + 2 + length
    return items


def check(items, state):
    if ERROR in items:
        code = items[ERROR][0]
        raise HomeKitError(ERRORS.get(code, f"the thermostat answered with error {code}"))
    if items.get(STATE, b"\0")[0] != state:
        raise HomeKitError("the thermostat answered out of order")


def hkdf(key, salt, info, length=32, digest=hashlib.sha512):
    """HKDF with SHA-512 (RFC 5869)."""
    salt, info = (v.encode() if isinstance(v, str) else v for v in (salt, info))
    prk = hmac.new(salt, key, digest).digest()
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), digest).digest()
        out, counter = out + block, counter + 1
    return out[:length]


def nonce(label):
    return label.encode().rjust(12, b"\0")


def to_bytes(number, length=None):
    return number.to_bytes(length or (number.bit_length() + 7) // 8, "big")


def srp_client(salt, server_public, password, username=b"Pair-Setup", hash=hashlib.sha512, n=N, g=G, a=None):
    """SRP-6a as in RFC 5054; returns (client public key, proof, session key, expected server proof)."""
    def h(*parts):
        return hash(b"".join(parts)).digest()
    size = (n.bit_length() + 7) // 8
    b = int.from_bytes(server_public, "big")
    if b % n == 0:
        raise HomeKitError("the thermostat sent an invalid key")
    k = int.from_bytes(h(to_bytes(n), to_bytes(g, size)), "big")
    x = int.from_bytes(h(salt, h(username + b":" + password)), "big")
    a = a or secrets.randbits(256)
    public = pow(g, a, n)
    u = int.from_bytes(h(to_bytes(public, size), to_bytes(b, size)), "big")
    shared = pow((b - k * pow(g, x, n)) % n, a + u * x, n)
    key = h(to_bytes(shared))
    n_xor_g = bytes(p ^ q for p, q in zip(h(to_bytes(n)), h(to_bytes(g))))
    proof = h(n_xor_g, h(username), salt, to_bytes(public), server_public, key)
    return to_bytes(public), proof, key, h(to_bytes(public), proof, key)


def raw(key):
    if isinstance(key, Ed25519PrivateKey):
        return key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return key.public_bytes(Encoding.Raw, PublicFormat.Raw)


# ----- HTTP over plain and encrypted connections -----

def read_response(read):
    """Reads one HTTP response; read(n) returns up to n bytes, or b"" when closed."""
    buffer = b""
    while b"\r\n\r\n" not in buffer:
        chunk = read(4096)
        if not chunk:
            raise HomeKitError("the thermostat closed the connection")
        buffer += chunk
    head, body = buffer.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split()[1])
    headers = {k.strip().lower(): v.strip() for k, v in (line.split(":", 1) for line in lines[1:] if ":" in line)}
    if headers.get("transfer-encoding", "").lower() == "chunked":
        data = b""
        while True:
            while b"\r\n" not in body:
                body += read(4096)
            size_line, body = body.split(b"\r\n", 1)
            size = int(size_line.split(b";")[0], 16)
            while len(body) < size + 2:
                more = read(4096)
                if not more:
                    raise HomeKitError("the thermostat closed the connection")
                body += more
            if size == 0:
                return status, data
            data, body = data + body[:size], body[size + 2:]
    length = int(headers.get("content-length", "0"))
    while len(body) < length:
        more = read(4096)
        if not more:
            raise HomeKitError("the thermostat closed the connection")
        body += more
    return status, body[:length]


def request(method, path, body=b"", content_type="application/pairing+tlv8", host="thermostat"):
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host}"]
    if body or method in ("POST", "PUT"):
        lines += [f"Content-Type: {content_type}", f"Content-Length: {len(body)}"]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


class Connection:
    """A HomeKit session: plain HTTP for pairing, encrypted after pair-verify."""

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.sock = socket.create_connection((host, port), timeout=15)
        self.write_key = self.read_key = None
        self.write_count = self.read_count = 0
        self.plain = b""

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def call(self, method, path, body=b"", content_type="application/pairing+tlv8"):
        data = request(method, path, body, content_type, self.host)
        if self.write_key:
            for i in range(0, len(data), 1024):  # encrypted frames hold at most 1024 bytes
                part = data[i:i + 1024]
                length = struct.pack("<H", len(part))
                sealed = ChaCha20Poly1305(self.write_key).encrypt(
                    b"\0" * 4 + struct.pack("<Q", self.write_count), part, length)
                self.write_count += 1
                self.sock.sendall(length + sealed)
        else:
            self.sock.sendall(data)
        return read_response(self.read)

    def read(self, size):
        if not self.read_key:
            return self.sock.recv(size)
        if not self.plain:
            length = self.exact(2)
            if not length:
                return b""
            sealed = self.exact(struct.unpack("<H", length)[0] + 16)
            try:
                self.plain = ChaCha20Poly1305(self.read_key).decrypt(
                    b"\0" * 4 + struct.pack("<Q", self.read_count), sealed, length)
            except InvalidTag:
                raise HomeKitError("could not decrypt the thermostat's answer")
            self.read_count += 1
        out, self.plain = self.plain[:size], self.plain[size:]
        return out

    def exact(self, size):
        data = b""
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            if not chunk:
                return b""
            data += chunk
        return data

    def tlv(self, path, *items):
        status, body = self.call("POST", path, tlv_encode(*items))
        if status >= 400 and not body:
            raise HomeKitError(f"the thermostat answered with HTTP {status}")
        return tlv_decode(body)


# ----- pairing -----

def pair(host, port, code, feature_flags=0):
    """Pair-setup with the 8 digit code from the display; returns what to save."""
    if not AVAILABLE:
        raise HomeKitError("install the Python package 'cryptography' first")
    digits = "".join(c for c in code if c.isdigit())
    if len(digits) != 8:
        raise HomeKitError("the code has 8 digits")
    password = f"{digits[:3]}-{digits[3:5]}-{digits[5:]}".encode()
    conn = Connection(host, port)
    try:
        # Method 1 is "pair setup with authentication", for accessories with an
        # Apple authentication chip, which feature flag 1 announces.
        m2 = conn.tlv("/pair-setup", (STATE, 1), (METHOD, 1 if feature_flags & 1 else 0))
        check(m2, 2)
        public, proof, key, server_proof = srp_client(m2[SALT], m2[PUBLIC_KEY], password)
        m4 = conn.tlv("/pair-setup", (STATE, 3), (PUBLIC_KEY, public), (PROOF, proof))
        check(m4, 4)
        if not hmac.compare_digest(m4.get(PROOF, b""), server_proof):
            raise HomeKitError("the thermostat's proof did not match")

        controller_id = str(uuid.uuid4()).upper()
        signing_key = Ed25519PrivateKey.generate()
        controller_x = hkdf(key, "Pair-Setup-Controller-Sign-Salt", "Pair-Setup-Controller-Sign-Info")
        signature = signing_key.sign(controller_x + controller_id.encode() + raw(signing_key.public_key()))
        inner = tlv_encode((IDENTIFIER, controller_id.encode()), (PUBLIC_KEY, raw(signing_key.public_key())),
                           (SIGNATURE, signature))
        session = ChaCha20Poly1305(hkdf(key, "Pair-Setup-Encrypt-Salt", "Pair-Setup-Encrypt-Info"))
        m6 = conn.tlv("/pair-setup", (STATE, 5), (ENCRYPTED_DATA, session.encrypt(nonce("PS-Msg05"), inner, None)))
        check(m6, 6)
        try:
            answer = tlv_decode(session.decrypt(nonce("PS-Msg06"), m6[ENCRYPTED_DATA], None))
        except (InvalidTag, KeyError):
            raise HomeKitError("could not read the thermostat's last pairing step")
        accessory_id, accessory_key = answer[IDENTIFIER], answer[PUBLIC_KEY]
        accessory_x = hkdf(key, "Pair-Setup-Accessory-Sign-Salt", "Pair-Setup-Accessory-Sign-Info")
        try:
            Ed25519PublicKey.from_public_bytes(accessory_key).verify(
                answer[SIGNATURE], accessory_x + accessory_id + accessory_key)
        except InvalidSignature:
            raise HomeKitError("the thermostat's signature did not match")
    finally:
        conn.close()
    return {
        "host": host, "port": port,
        "controller_id": controller_id,
        "controller_key": raw(signing_key).hex(),
        "accessory_id": accessory_id.decode(),
        "accessory_key": accessory_key.hex(),
    }


def verify(pairing):
    """Pair-verify: opens an encrypted session with a paired thermostat."""
    conn = Connection(pairing["host"], pairing["port"])
    try:
        ephemeral = X25519PrivateKey.generate()
        m2 = conn.tlv("/pair-verify", (STATE, 1), (PUBLIC_KEY, raw(ephemeral.public_key())))
        check(m2, 2)
        accessory_public = m2[PUBLIC_KEY]
        shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(accessory_public))
        session = ChaCha20Poly1305(hkdf(shared, "Pair-Verify-Encrypt-Salt", "Pair-Verify-Encrypt-Info"))
        try:
            answer = tlv_decode(session.decrypt(nonce("PV-Msg02"), m2[ENCRYPTED_DATA], None))
        except (InvalidTag, KeyError):
            raise HomeKitError("could not read the thermostat's answer; pair again")
        if answer.get(IDENTIFIER, b"").decode() != pairing["accessory_id"]:
            raise HomeKitError("a different device answered; pair again")
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(pairing["accessory_key"])).verify(
                answer[SIGNATURE], accessory_public + answer[IDENTIFIER] + raw(ephemeral.public_key()))
        except InvalidSignature:
            raise HomeKitError("the thermostat's signature did not match; pair again")
        signing_key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(pairing["controller_key"]))
        controller_id = pairing["controller_id"].encode()
        signature = signing_key.sign(raw(ephemeral.public_key()) + controller_id + accessory_public)
        inner = tlv_encode((IDENTIFIER, controller_id), (SIGNATURE, signature))
        m4 = conn.tlv("/pair-verify", (STATE, 3), (ENCRYPTED_DATA, session.encrypt(nonce("PV-Msg03"), inner, None)))
        check(m4, 4)
        conn.write_key = hkdf(shared, "Control-Salt", "Control-Write-Encryption-Key")
        conn.read_key = hkdf(shared, "Control-Salt", "Control-Read-Encryption-Key")
        return conn
    except BaseException:
        conn.close()
        raise


def short_type(value):
    """'0000004A-0000-1000-8000-0026BB765291' or '4A' -> '4A'."""
    return value.split("-")[0].lstrip("0").upper() or "0"


def find_thermostat(accessories):
    """Returns {name: (aid, iid)} for the characteristics we read."""
    for accessory in accessories["accessories"]:
        for service in accessory["services"]:
            if short_type(service["type"]) == THERMOSTAT:
                found = {}
                for c in service["characteristics"]:
                    name = CHARACTERISTICS.get(short_type(c["type"]))
                    if name:
                        found[name] = (accessory["aid"], c["iid"])
                if "temp" in found:
                    return found
    raise HomeKitError("no thermostat found among the HomeKit services")


def load_pairing():
    try:
        return json.loads(PAIRING_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def save_pairing(pairing):
    PAIRING_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = PAIRING_FILE.with_suffix(".part")
    # Holds the key that lets this app talk to the thermostat: only for you.
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(pairing, f, indent=2)
    os.replace(temporary, PAIRING_FILE)


# ----- reading, used by app.py -----

class Thermostat(threading.Thread):
    """Reads the thermostat every minute and stores the values."""

    def __init__(self, store, interval=60):
        super().__init__(daemon=True)
        self.store, self.interval = store, interval
        self.pairing = load_pairing()
        self.latest, self.error = None, None
        self.conn, self.ids = None, None

    @property
    def enabled(self):
        return AVAILABLE and bool(self.pairing)

    def read_once(self):
        if not self.conn:
            self.conn = verify(self.pairing)
            if not self.ids:
                status, body = self.conn.call("GET", "/accessories")
                if status != 200:
                    raise HomeKitError(f"the thermostat answered with HTTP {status}")
                self.ids = find_thermostat(json.loads(body))
        query = ",".join(f"{aid}.{iid}" for aid, iid in self.ids.values())
        status, body = self.conn.call("GET", f"/characteristics?id={query}")
        if status not in (200, 207):
            raise HomeKitError(f"the thermostat answered with HTTP {status}")
        values = {(c["aid"], c["iid"]): c.get("value") for c in json.loads(body)["characteristics"]}
        reading = {name: values.get(key) for name, key in self.ids.items()}
        reading["heating"] = 1 if reading.get("state") == 1 else 0 if reading.get("state") is not None else None
        return reading

    def run(self):
        while True:
            try:
                reading = self.read_once()
                now = int(time.time())
                self.store.add_thermostat(now, reading)
                self.latest = {"ts": now, **reading}
                if self.error:
                    print("The thermostat answers again", flush=True)
                self.error = None
            except Exception as exc:  # keep trying, with a fresh session
                if self.conn:
                    self.conn.close()
                self.conn = None
                if not self.error:
                    print(f"Could not read the thermostat: {exc}", flush=True)
                self.error = str(exc) or type(exc).__name__
            time.sleep(self.interval)


# ----- command line -----

def feature_flags(host, port):
    """The 'ff' value the thermostat announces; 0 when it cannot be looked up."""
    try:
        import subprocess
        name = host.split(".")[0]
        out = subprocess.run(["dns-sd", "-L", name, "_hap._tcp", "local"], capture_output=True, text=True, timeout=4)
        text = out.stdout
    except Exception:
        return 0
    for part in text.split():
        if part.startswith("ff="):
            return int(part[3:])
    return 0


def main(argv):
    if len(argv) >= 2 and argv[1] == "pair":
        if not AVAILABLE:
            sys.exit("Install the Python package 'cryptography' first: pip install cryptography")
        if load_pairing():
            sys.exit(f"Already paired ({PAIRING_FILE}). Run 'python3 thermostat.py unpair' first.")
        host = argv[2] if len(argv) > 2 else input("Thermostat hostname or IP address: ").strip()
        port = int(argv[3]) if len(argv) > 3 else 80
        flags = int(os.environ.get("HOMEKIT_FF", feature_flags(host, port) if os.name != "nt" else 0))
        code = input("8-digit code on the thermostat's display: ")
        print("Pairing, this can take a minute…", flush=True)
        try:
            pairing = pair(host, port, code, flags)
        except (HomeKitError, OSError) as exc:
            sys.exit(f"Pairing failed: {exc}")
        save_pairing(pairing)
        print(f"Paired. Saved in {PAIRING_FILE}. Restart the app to start reading the thermostat.")
    elif len(argv) >= 2 and argv[1] == "unpair":
        pairing = load_pairing()
        if not pairing:
            sys.exit("Not paired.")
        try:
            conn = verify(pairing)
            answer = conn.tlv("/pairings", (STATE, 1), (METHOD, 4), (IDENTIFIER, pairing["controller_id"].encode()))
            conn.close()
            check(answer, 2)
        except (HomeKitError, OSError) as exc:
            print(f"The thermostat could not be told ({exc}). Reset HomeKit on it to be sure.")
        PAIRING_FILE.unlink()
        print("Unpaired.")
    elif len(argv) >= 2 and argv[1] == "read":
        t = Thermostat(None)
        if not t.enabled:
            sys.exit("Not paired, or the package 'cryptography' is missing.")
        print(json.dumps(t.read_once(), indent=2))
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
