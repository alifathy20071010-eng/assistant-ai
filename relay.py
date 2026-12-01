"""Assistant.AI shared module: crypto + Supabase relay transport.
The relay only ever sees ciphertext. Needs: cryptography (and the Python standard library)."""
import base64, hashlib, hmac, json, os, time, secrets
import urllib.request, urllib.error, urllib.parse

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes, serialization

PROTO = "AAI1"
TABLE = "relay_messages"
MAX_SKEW = 300  # seconds a command stays valid


def b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ---------- keys / codes ----------
def gen_keypair():
    sk = X25519PrivateKey.generate()
    raw_sk = sk.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    raw_pk = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return raw_sk, raw_pk


def dh(sk: bytes, pk: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(sk).exchange(X25519PublicKey.from_public_bytes(pk))


def new_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    raw = "".join(secrets.choice(alphabet) for _ in range(20))
    return "-".join(raw[i:i + 4] for i in range(0, 20, 4))


def norm_code(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def _hkdf(secret: bytes, salt: bytes, info: bytes, n: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(secret)


def pair_channel(code: str) -> str:
    return "p-" + hashlib.sha256(b"AAI-chan" + norm_code(code).encode()).hexdigest()[:32]


def pair_mac(code: str, ctl_pk: bytes) -> bytes:
    key = _hkdf(norm_code(code).encode(), b"AAI-pairmac", b"v1", 32)
    return hmac.new(key, ctl_pk, hashlib.sha256).digest()


def derive_session(shared: bytes, code: str) -> dict:
    salt = hashlib.sha256(b"AAI-salt" + norm_code(code).encode()).digest()
    okm = _hkdf(shared, salt, b"AssistantAI-v1", 80)
    return {"k_c2p": b64e(okm[:32]), "k_p2c": b64e(okm[32:64]), "sid": "s-" + okm[64:80].hex()}


def sas(pc_pk: bytes, ctl_pk: bytes) -> str:
    n = int.from_bytes(hashlib.sha256(b"AAI-sas" + pc_pk + ctl_pk).digest()[:4], "big") % 1000000
    return f"{n:06d}"[:3] + " " + f"{n:06d}"[3:]


def fingerprint(pk: bytes) -> str:
    h = hashlib.sha256(pk).hexdigest()[:16]
    return ":".join(h[i:i + 4] for i in range(0, 16, 4))


# ---------- encryption ----------
def seal(key_b64: str, obj: dict, aad: str) -> str:
    nonce = os.urandom(12)
    ct = AESGCM(b64d(key_b64)).encrypt(nonce, json.dumps(obj, ensure_ascii=False).encode(), aad.encode())
    return b64e(nonce + ct)


def unseal(key_b64: str, blob: str, aad: str) -> dict:
    raw = b64d(blob)
    return json.loads(AESGCM(b64d(key_b64)).decrypt(raw[:12], raw[12:], aad.encode()))


# ---------- pairing string ----------
def make_pairing_string(url: str, anon_key: str, code: str, pc_pk: bytes, device_name: str) -> str:
    d = {"u": url, "k": anon_key, "c": code, "p": b64e(pc_pk), "d": device_name}
    return PROTO + "." + b64e(json.dumps(d, separators=(",", ":")).encode())


def parse_pairing_string(s: str) -> dict:
    s = "".join(s.split())
    if not s.startswith(PROTO + "."):
        raise ValueError("ده مش كود pairing صحيح (لازم يبدأ بـ AAI1.)")
    d = json.loads(b64d(s[len(PROTO) + 1:]))
    for k in ("u", "k", "c", "p"):
        if k not in d:
            raise ValueError("كود pairing ناقص")
    d["pk_bytes"] = b64d(d["p"])
    return d


# ---------- Supabase transport ----------
class RelayError(Exception):
    pass


class Relay:
    def __init__(self, url: str, anon_key: str, timeout: int = 20):
        self.url = url.rstrip("/")
        self.key = anon_key.strip()
        self.timeout = timeout

    def _req(self, method, path, body=None, extra=None):
        headers = {"apikey": self.key, "Content-Type": "application/json", "User-Agent": "AssistantAI/1.0"}
        if not self.key.startswith("sb_"):   # new-style publishable keys are not JWTs: apikey header only
            headers["Authorization"] = "Bearer " + self.key
        headers.update(extra or {})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")[:300]
            raise RelayError(f"HTTP {e.code}: {msg}")
        except Exception as e:
            raise RelayError(str(e))

    def send(self, channel: str, sender: str, payload: str):
        self._req("POST", f"/rest/v1/{TABLE}", {"channel": channel, "sender": sender, "payload": payload},
                  {"Prefer": "return=minimal"})

    def fetch(self, channel: str, after_id: int = 0, not_sender: str = None, limit: int = 100, desc: bool = False):
        q = {"channel": "eq." + channel, "id": f"gt.{int(after_id)}", "select": "id,sender,payload,created_at",
             "order": "id." + ("desc" if desc else "asc"), "limit": str(limit)}
        if not_sender:
            q["sender"] = "neq." + not_sender
        return self._req("GET", f"/rest/v1/{TABLE}?" + urllib.parse.urlencode(q)) or []

    def purge(self):
        self._req("POST", "/rest/v1/rpc/relay_purge", {})

    def test(self) -> str:
        self._req("GET", f"/rest/v1/{TABLE}?select=id&limit=1")
        return "ok"
