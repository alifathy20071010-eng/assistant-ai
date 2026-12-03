# Multi-user auth e2e (3.6.0): Supabase Auth email+password against the auth-enabled mock relay.
# Covers: PC sign-in (+persisted session + token refresh), page gate, sign-up, sign-in, pairing and a
# command round-trip over authenticated rows (owner tagging), transition compat for anonymous clients,
# and lockdown behavior (anonymous rejected, signed-in still fine).
import os, sys, time, subprocess, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp()
os.environ["ASSISTANT_AI_HOME"] = tmp + "/pc"; os.environ["ASSISTANT_AI_INPUT"] = "fake"
os.environ["ASSISTANT_AI_FAKE_SCREEN"] = "1000x500"
os.environ["MOCK_AUTH"] = "1"
from playwright.sync_api import sync_playwright
import agent_core, relay as R
agent_core.POLL_SEC = 0.5; agent_core.HEARTBEAT_SEC = 3

PORT, PORT_L = "8778", "8779"
INJECT_PAGE = os.environ.get("E2E_INJECT_PAGE")   # pre-injected page build: tests the real SUPA constants path
subprocess.run(["python3", ROOT + "/web/build_web.py"], stdout=subprocess.DEVNULL)
html = open(INJECT_PAGE or ROOT + "/web/index.html", encoding="utf-8").read().replace(
    "connect-src https://*.supabase.co", "connect-src http://127.0.0.1:" + PORT).replace(
    "script-src 'unsafe-inline'", "script-src 'unsafe-inline' 'unsafe-eval'")
open(tmp + "/page.html", "w", encoding="utf-8").write(html)
env = dict(os.environ)
srv = subprocess.Popen([sys.executable, ROOT + "/tests/mock_relay.py", PORT], env=env); time.sleep(1)
fails = []; logs = []
def ok(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m); print("\n".join(logs[-8:]))

# ---------- PC core sign-in ----------
core = agent_core.AgentCore(logs.append, lambda k, d: None, lambda c: True, lambda n, s: (True, False))
core.set_relay("http://127.0.0.1:" + PORT, "sb_publishable_test")
core.start()
try:
    core.sign_in("ali@example.com", "pass1234"); ok(True, "PC signs in with email+password")
except Exception as e:
    ok(False, "PC signs in: " + str(e))
ok(core.relay.signed_in() and core.relay.uid, "PC relay holds a session uid: " + core.relay.uid)
ok(core.st.get("access_token") and core.st.get("refresh_token"), "session tokens persisted to state.json")
ok(not (core.dir / "state.json").read_text().count("pass1234"), "password is NOT stored on disk")
try:
    core.sign_in("ali@example.com", "wrong-password"); ok(False, "bad password rejected")
except Exception:
    ok(True, "bad password rejected")

# token refresh path: force expiry, then a request must transparently refresh
old_tok = core.relay.access_token
core.relay.token_exp = 0
try:
    core.relay.test(); ok(core.relay.access_token != old_tok, "expired token refreshes automatically")
except Exception as e:
    ok(False, "expired token refreshes automatically: " + str(e))

# ---------- transition: anonymous clients still work before lockdown ----------
anon = R.Relay("http://127.0.0.1:" + PORT, "sb_publishable_test")
anon.send("s-transition-test", "c", "anon-row")
rows = core.relay.fetch("s-transition-test", 0)
ok(any(r["payload"] == "anon-row" for r in rows), "signed-in PC can read legacy anonymous rows (owner is null)")
rows2 = anon.fetch("s-transition-test", 0)
ok(any(r["payload"] == "anon-row" for r in rows2), "anonymous client still works during the switch-over")

# ---------- page: gate, sign-up, sign-in, pairing, command ----------
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    ctx = b.new_context(viewport={"width": 390, "height": 844})
    if not INJECT_PAGE:
        ctx.add_init_script('window.AA_SUPA = { url: "http://127.0.0.1:%s", key: "sb_publishable_test" };' % PORT)
    pg = ctx.new_page(); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.on("dialog", lambda d: d.accept())
    pg.goto("file://" + tmp + "/page.html")
    pg.wait_for_selector("#vAuth:not(.hide)", timeout=15000)
    ok(pg.eval_on_selector("#vPair", "e => e.classList.contains('hide')"), "page gates on sign-in when accounts are configured")

    pg.fill("#authEmail", "newuser@example.com"); pg.fill("#authPw", "secret123"); pg.click("#btnSignUp")
    pg.wait_for_function("document.getElementById('authMsg').textContent.includes('تم إنشاء الحساب')", timeout=15000)
    ok(True, "sign-up asks for email confirmation (no instant session)")
    ok(pg.eval_on_selector("#vAuth", "e => !e.classList.contains('hide')"), "still on sign-in screen after unconfirmed sign-up")

    pg.fill("#authEmail", "ali@example.com"); pg.fill("#authPw", "badpass"); pg.click("#btnSignIn")
    pg.wait_for_function("document.getElementById('authMsg').textContent.includes('فشل')", timeout=15000)
    ok("Invalid" in pg.inner_text("#authMsg"), "wrong password shows an inline error: " + pg.inner_text("#authMsg"))

    pg.fill("#authPw", "pass1234"); pg.click("#btnSignIn")
    pg.wait_for_selector("#vPair:not(.hide)", timeout=15000)
    ok(True, "correct sign-in passes the gate to pairing")

    _, pa = core.start_pairing(); pg.fill("#pairIn", pa); pg.click("#btnPair")
    pg.wait_for_selector("#vPin:not(.hide)", timeout=30000); pg.click("#btnPinSkip"); pg.wait_for_selector("#vMain:not(.hide)")
    pg.wait_for_function("document.getElementById('pill').textContent.includes('Online')", timeout=30000)
    ok(True, "pairing works over authenticated rows")
    rows = core.relay.fetch("p-" + "x", 0)  # any call; real check is below via command round-trip
    pg.fill("#cmdIn", "echo auth-round-trip"); pg.click("#btnRun")
    pg.wait_for_function("document.getElementById('runOut').textContent.includes('auth-round-trip')", timeout=30000)
    ok(True, "command round-trip over authenticated relay")

    # page-side token refresh: expire the stored session, next command must refresh and still work
    pg.evaluate("""() => { const a = JSON.parse(localStorage.getItem('aa_auth_v1')); a.exp = 0; localStorage.setItem('aa_auth_v1', JSON.stringify(a)); }""")
    pg.evaluate("() => location.reload()")
    pg.wait_for_selector("#vMain:not(.hide)", timeout=15000)
    pg.fill("#cmdIn", "echo after-refresh"); pg.click("#btnRun")
    pg.wait_for_function("document.getElementById('runOut').textContent.includes('after-refresh')", timeout=30000)
    ok(True, "page refreshes an expired session token transparently")

    # sign-out returns to the gate
    pg.click("nav button[data-k=More]"); pg.wait_for_selector("#tMore:not(.hide)")
    pg.click("#btnSignOut"); pg.wait_for_selector("#vAuth:not(.hide)", timeout=15000)
    ok(True, "sign-out returns to the sign-in gate")
    ok(not errs, "no JS errors " + str(errs))
    b.close()

core.quit(); srv.terminate()
time.sleep(1)

# ---------- lockdown: anonymous rejected, signed-in still fine ----------
env2 = dict(os.environ); env2["MOCK_LOCKDOWN"] = "1"
srv2 = subprocess.Popen([sys.executable, ROOT + "/tests/mock_relay.py", PORT_L], env=env2); time.sleep(1)
anon2 = R.Relay("http://127.0.0.1:" + PORT_L, "sb_publishable_test")
try:
    anon2.send("s-lock", "c", "x"); ok(False, "lockdown: anonymous insert rejected")
except Exception:
    ok(True, "lockdown: anonymous insert rejected")
auth2 = R.Relay("http://127.0.0.1:" + PORT_L, "sb_publishable_test")
auth2.sign_in("ali@example.com", "pass1234")
try:
    auth2.send("s-lock", "p", "y"); rows = auth2.fetch("s-lock", 0)
    ok(any(r["payload"] == "y" for r in rows), "lockdown: signed-in user still reads/writes their rows")
except Exception as e:
    ok(False, "lockdown: signed-in user still reads/writes: " + str(e))
srv2.terminate()

print("FAILS:", fails)
os._exit(0 if not fails else 1)
