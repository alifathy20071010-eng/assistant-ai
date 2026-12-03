# Unit checks for relay hardening: transient classification and the one-time retry on idempotent requests.
import os, sys, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
import relay as R

fails = []
def ok(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m)

ok(R.Relay._transient("HTTP 503: {}") and R.Relay._transient("timed out") and R.Relay._transient("Connection reset by peer"),
   "transient errors classified")
ok(not R.Relay._transient("HTTP 401: {}") and not R.Relay._transient("HTTP 403: row-level security"),
   "permanent errors not retried")

# fake urlopen: fail once with a transient error, then succeed; count calls
import urllib.request
calls = {"n": 0}
class FakeResp:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return b"[]"
def flaky(req, timeout=20):
    calls["n"] += 1
    if calls["n"] == 1: raise TimeoutError("timed out")
    return FakeResp()
urllib.request.urlopen, orig = flaky, urllib.request.urlopen
R.time.sleep = lambda s: None   # don't actually wait
rl = R.Relay("http://x", "sb_publishable_test")
try:
    rows = rl.fetch("s-any", 0)
    ok(rows == [] and calls["n"] == 2, "idempotent fetch retried once then succeeds")
except Exception as e:
    ok(False, "idempotent fetch retried once then succeeds: " + str(e))

# sends are never retried
calls["n"] = 0
def always_fail(req, timeout=20):
    calls["n"] += 1; raise TimeoutError("timed out")
urllib.request.urlopen = always_fail
try:
    rl.send("s-any", "c", "x"); ok(False, "send not retried")
except R.RelayError:
    ok(calls["n"] == 1, "send not retried (single attempt)")
urllib.request.urlopen = orig

print("FAILS:", fails)
os._exit(0 if not fails else 1)
