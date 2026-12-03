# Mock Supabase relay for tests: in-memory PostgREST emulation of the endpoints relay.py uses.
# Usage: python3 tests/mock_relay.py [port]
# MOCK_AUTH=1 enables Supabase Auth emulation + owner RLS; MOCK_LOCKDOWN=1 disables anonymous access.
import json, os, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ROWS = []
LOCK = threading.Lock()
NEXT = [1]
AUTH = os.environ.get("MOCK_AUTH") == "1"
LOCKDOWN = os.environ.get("MOCK_LOCKDOWN") == "1"
USERS = json.loads(os.environ.get("MOCK_USERS") or '{"ali@example.com": "pass1234"}')   # email -> password
TOKENS = {}    # access_token -> uid
REFRESH = {}   # refresh_token -> uid
SEQ = [0]


def _uid(email):
    return "u-" + str(abs(hash(email)) % 10 ** 8)


def _auth_uid(headers):
    a = headers.get("Authorization") or ""
    if a.startswith("Bearer "):
        return TOKENS.get(a[7:])
    return None


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "apikey, authorization, content-type, prefer, x-client-info")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(200)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if AUTH and u.path == "/auth/v1/signup":
            try:
                d = json.loads(raw or b"{}")
            except Exception:
                self._send(400, b'{"message":"bad json"}')
                return
            email, pw = d.get("email", ""), d.get("password", "")
            if not email or not pw:
                self._send(400, b'{"msg":"Signup requires a valid email and password"}')
                return
            USERS[email] = pw
            self._send(200, json.dumps({"user": {"id": _uid(email), "email": email}}).encode())   # confirm-email style: no session
            return
        if AUTH and u.path == "/auth/v1/token":
            try:
                d = json.loads(raw or b"{}")
            except Exception:
                self._send(400, b'{"message":"bad json"}')
                return
            grant = (q.get("grant_type") or [""])[0]
            uid = None
            if grant == "password":
                email, pw = d.get("email", ""), d.get("password", "")
                if USERS.get(email) == pw:
                    uid = _uid(email)
            elif grant == "refresh_token":
                uid = REFRESH.get(d.get("refresh_token", ""))
            if not uid:
                self._send(400, b'{"error":"invalid_grant","error_description":"Invalid login credentials"}')
                return
            with LOCK:
                SEQ[0] += 1
                at, rt = "atk.%s.%d" % (uid, SEQ[0]), "rtk.%s.%d" % (uid, SEQ[0])
                TOKENS[at] = uid
                if grant == "password":
                    REFRESH[rt] = uid
                else:
                    rt = d.get("refresh_token")
                email = next((e for e in USERS if _uid(e) == uid), uid)
            self._send(200, json.dumps({"access_token": at, "refresh_token": rt, "expires_in": 3600,
                                        "token_type": "bearer", "user": {"id": uid, "email": email}}).encode())
            return
        if u.path == "/rest/v1/relay_messages":
            try:
                d = json.loads(raw or b"{}")
            except Exception:
                self._send(400, b'{"message":"bad json"}')
                return
            uid = _auth_uid(self.headers) if AUTH else None
            if AUTH:
                if uid:
                    if d.get("owner") != uid:
                        self._send(403, b'{"message":"new row violates row-level security policy"}')
                        return
                elif LOCKDOWN:
                    self._send(401, b'{"message":"permission denied for table relay_messages"}')
                    return
            with LOCK:
                rid = NEXT[0]
                NEXT[0] += 1
                ROWS.append({"id": rid, "channel": d.get("channel"), "sender": d.get("sender"),
                             "payload": d.get("payload"), "created_at": _now(), "_ts": time.time(),
                             "owner": uid})
            self._send(201)
            return
        if u.path == "/rest/v1/rpc/relay_purge":
            with LOCK:
                cutoff = time.time() - 3600
                ROWS[:] = [r for r in ROWS if r["_ts"] >= cutoff]
            self._send(200, b"null")
            return
        if u.path == "/rest/v1/rpc/relay_purge_live":
            with LOCK:
                live = {}
                for r in ROWS:
                    ch = r["channel"] or ""
                    if ch.startswith("s-") and ch.endswith("v"):
                        live.setdefault(ch, []).append(r)
                drop = set()
                for rs in live.values():
                    rs.sort(key=lambda r: r["id"])
                    for r in rs[:-2]:
                        drop.add(r["id"])
                ROWS[:] = [r for r in ROWS if r["id"] not in drop]
            self._send(200, b"null")
            return
        self._send(404, b"{}")

    def do_GET(self):
        u = urlparse(self.path)
        if u.path != "/rest/v1/relay_messages":
            self._send(404, b"{}")
            return
        uid = _auth_uid(self.headers) if AUTH else None
        if AUTH and LOCKDOWN and not uid:
            self._send(401, b'{"message":"permission denied for table relay_messages"}')
            return
        q = parse_qs(u.query)

        def filt(name):
            return q.get(name, [None])[0]

        channel, rid, sender = filt("channel"), filt("id"), filt("sender")
        order = filt("order") or "id.asc"
        try:
            limit = int(filt("limit") or 100)
        except ValueError:
            limit = 100
        with LOCK:
            rows = list(ROWS)
        if AUTH and uid:
            rows = [r for r in rows if r.get("owner") == uid or (not LOCKDOWN and r.get("owner") is None)]
        if channel and channel.startswith("eq."):
            rows = [r for r in rows if r["channel"] == channel[3:]]
        if rid and rid.startswith("gt."):
            rows = [r for r in rows if r["id"] > int(rid[3:])]
        if sender and sender.startswith("neq."):
            rows = [r for r in rows if r["sender"] != sender[4:]]
        rows.sort(key=lambda r: r["id"], reverse=(order == "id.desc"))
        rows = rows[:limit]
        out = [{"id": r["id"], "sender": r["sender"], "payload": r["payload"], "created_at": r["created_at"]} for r in rows]
        self._send(200, json.dumps(out).encode())


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8775
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
