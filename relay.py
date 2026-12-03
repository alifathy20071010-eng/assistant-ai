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
        # Supabase Auth session (multi-user). Set directly or via sign_in(); on_token persists refreshes.
        self.access_token = ""
        self.refresh_token = ""
        self.token_exp = 0.0
        self.uid = ""
        self.on_token = None       # callback(access_token, refresh_token, token_exp, uid)

    # ---------- Supabase Auth ----------
    def _auth(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(self.url + "/auth/v1/" + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"apikey": self.key, "Content-Type": "application/json", "User-Agent": "AssistantAI/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")[:300]
            raise RelayError(f"auth HTTP {e.code}: {msg}")
        except Exception as e:
            raise RelayError(str(e))

    def _set_session(self, d: dict):
        self.access_token = d.get("access_token", "")
        self.refresh_token = d.get("refresh_token", "")
        self.token_exp = time.time() + int(d.get("expires_in", 3600)) - 60
        self.uid = (d.get("user") or {}).get("id", "")
        if not self.uid:
            raise RelayError("auth: no user id in response")
        if self.on_token:
            self.on_token(self.access_token, self.refresh_token, self.token_exp, self.uid)

    def sign_in(self, email: str, password: str):
        self._set_session(self._auth("token?grant_type=password", {"email": email.strip(), "password": password}))

    def sign_out(self):
        self.access_token = self.refresh_token = self.uid = ""
        self.token_exp = 0.0
        if self.on_token:
            self.on_token("", "", 0.0, "")

    def signed_in(self) -> bool:
        return bool(self.access_token and self.uid)

    def _ensure_token(self):
        if self.refresh_token and time.time() >= self.token_exp:
            self._set_session(self._auth("token?grant_type=refresh_token", {"refresh_token": self.refresh_token}))

    @staticmethod
    def _transient(err: str) -> bool:
        e = err.lower()
        return any(k in e for k in ("timed out", "timeout", "connection reset", "connection aborted", "eof",
                                    "connection refused", "name or service not known", "temporary failure",
                                    "http 500", "http 502", "http 503", "http 504"))

    def _req(self, method, path, body=None, extra=None, _retried=False, _safe=False):
        # _safe=True marks idempotent requests (reads, purges) that may be retried once on a transient failure.
        # Sends are never retried: a retried insert could duplicate a command on the relay.
        if self.refresh_token:
            self._ensure_token()
        headers = {"apikey": self.key, "Content-Type": "application/json", "User-Agent": "AssistantAI/1.0"}
        if self.access_token:
            headers["Authorization"] = "Bearer " + self.access_token
        elif not self.key.startswith("sb_"):   # new-style publishable keys are not JWTs: apikey header only
            headers["Authorization"] = "Bearer " + self.key
        headers.update(extra or {})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            if e.code == 401 and self.refresh_token and not _retried:
                self._set_session(self._auth("token?grant_type=refresh_token", {"refresh_token": self.refresh_token}))
                return self._req(method, path, body, extra, _retried=True)
            msg = e.read().decode("utf-8", "replace")[:300]
            err = RelayError(f"HTTP {e.code}: {msg}")
        except Exception as e:
            err = RelayError(str(e))
        if _safe and not _retried and self._transient(str(err)):
            time.sleep(1.0)
            return self._req(method, path, body, extra, _retried=True, _safe=True)
        raise err

    def send(self, channel: str, sender: str, payload: str):
        row = {"channel": channel, "sender": sender, "payload": payload}
        if self.uid:
            row["owner"] = self.uid
        self._req("POST", f"/rest/v1/{TABLE}", row,
                  {"Prefer": "return=minimal"})

    def fetch(self, channel: str, after_id: int = 0, not_sender: str = None, limit: int = 100, desc: bool = False):
        q = {"channel": "eq." + channel, "id": f"gt.{int(after_id)}", "select": "id,sender,payload,created_at",
             "order": "id." + ("desc" if desc else "asc"), "limit": str(limit)}
        if not_sender:
            q["sender"] = "neq." + not_sender
        return self._req("GET", f"/rest/v1/{TABLE}?" + urllib.parse.urlencode(q), _safe=True) or []

    def purge(self):
        self._req("POST", "/rest/v1/rpc/relay_purge", {}, _safe=True)

    def purge_live(self):
        self._req("POST", "/rest/v1/rpc/relay_purge_live", {}, _safe=True)

    def test(self) -> str:
        self._req("GET", f"/rest/v1/{TABLE}?select=id&limit=1", _safe=True)
        return "ok"
