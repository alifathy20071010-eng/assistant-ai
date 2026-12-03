# Controller sign-in e2e (3.6.0): assistant_ctl.py against a LOCKDOWN auth mock.
# Covers: anonymous pairing rejected after lockdown, signin (password via --password / env, cached session,
# no password on disk), pairing + command round-trip signed in, transparent token refresh, signout.
import os, sys, time, json, subprocess, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp()
os.environ["ASSISTANT_AI_HOME"] = tmp + "/pc"
os.environ["ASSISTANT_AI_INPUT"] = "fake"; os.environ["ASSISTANT_AI_FAKE_SCREEN"] = "1000x500"
os.environ["MOCK_AUTH"] = "1"; os.environ["MOCK_LOCKDOWN"] = "1"
import agent_core
agent_core.POLL_SEC = 0.5; agent_core.HEARTBEAT_SEC = 2
PORT = "8781"
srv = subprocess.Popen([sys.executable, ROOT + "/tests/mock_relay.py", PORT], env=dict(os.environ)); time.sleep(1)
URL, KEY = "http://127.0.0.1:" + PORT, "sb_publishable_test"
CTL = [sys.executable, ROOT + "/controller/assistant_ctl.py"]
fails = []; logs = []
def ok(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m); print("\n".join(logs[-8:]))
def ctl(home, *a):
    env = dict(os.environ); env["ASSISTANT_CTL_HOME"] = home
    return subprocess.run(CTL + list(a), capture_output=True, text=True, env=env, timeout=120)

core = agent_core.AgentCore(logs.append, lambda k, d: None, lambda c: True, lambda n, s: (True, False))
core.set_relay(URL, KEY); core.start()
core.sign_in("ali@example.com", "pass1234")

# --- anonymous controller can no longer pair after lockdown
homeA = tmp + "/ctlA"
code, pstr = core.start_pairing()
r = ctl(homeA, "pair", pstr, "--timeout", "10")
ok(r.returncode != 0 and "401" in (r.stdout + r.stderr), "anonymous pairing rejected after lockdown: " + (r.stdout + r.stderr).strip()[:120])

# --- signed-in controller
homeB = tmp + "/ctlB"
r = ctl(homeB, "signin", "ali@example.com", "--password", "pass1234", "--url", URL, "--key", KEY)
ok("SIGNED IN" in r.stdout, "ctl signin: " + r.stdout.strip())
auth = json.loads(open(homeB + "/auth.json").read())
ok("pass1234" not in json.dumps(auth) and auth.get("refresh_token"), "session cached, password NOT on disk")

r = ctl(homeB, "signin", "ali@example.com", "--password", "wrongpass", "--url", URL, "--key", KEY)
ok(r.returncode != 0 and "Sign-in failed" in r.stderr, "wrong password rejected: " + r.stderr.strip()[:100])

code, pstr = core.start_pairing()
r = ctl(homeB, "pair", pstr, "--name", "pc-auth", "--timeout", "30")
ok("PAIRED" in r.stdout, "signed-in pairing works after lockdown: " + r.stdout.strip().splitlines()[-1] if r.stdout else r.stderr)

# env-var password path, url/key taken from the paired device
env = dict(os.environ); env["ASSISTANT_CTL_HOME"] = homeB; env["AAI_CTL_PASSWORD"] = "pass1234"
r = subprocess.run(CTL + ["signin", "ali@example.com"], capture_output=True, text=True, env=env, timeout=60)
ok("SIGNED IN" in r.stdout, "signin via AAI_CTL_PASSWORD env + url/key from devices.json")

r = ctl(homeB, "run", "pc-auth", "echo ctl-auth-ok", "--timeout", "30")
ok("ctl-auth-ok" in r.stdout, "command round-trip signed in: " + r.stdout.strip()[:120])

# transparent token refresh: expire the cached token, next call must refresh and work
a = json.loads(open(homeB + "/auth.json").read()); a["token_exp"] = 0
open(homeB + "/auth.json", "w").write(json.dumps(a))
r = ctl(homeB, "info", "pc-auth", "--timeout", "30")
ok(r.returncode == 0 and r.stdout.strip(), "expired session refreshes transparently: " + r.stdout.strip().splitlines()[0] if r.stdout else r.stderr)
a2 = json.loads(open(homeB + "/auth.json").read())
ok(a2["access_token"] != a["access_token"], "refreshed token persisted back to auth.json")

r = ctl(homeB, "signout")
ok("Signed out" in r.stdout and not os.path.exists(homeB + "/auth.json"), "signout removes the cached session")

core.quit(); srv.terminate()
print("FAILS:", fails)
os._exit(0 if not fails else 1)
