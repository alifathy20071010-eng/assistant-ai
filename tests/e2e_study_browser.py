import os, sys, time, subprocess, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp(); os.environ["ASSISTANT_AI_HOME"] = tmp + "/pc"; os.environ["ASSISTANT_AI_INPUT"] = "fake"
from playwright.sync_api import sync_playwright
import agent_core
agent_core.POLL_SEC = 0.5; agent_core.HEARTBEAT_SEC = 3
subprocess.run(["python3", ROOT + "/web/build_web.py"], stdout=subprocess.DEVNULL)
html = open(ROOT + "/web/index.html", encoding="utf-8").read().replace("connect-src https://*.supabase.co", "connect-src http://127.0.0.1:8776").replace("script-src 'unsafe-inline'", "script-src 'unsafe-inline' 'unsafe-eval'")
open(tmp + "/page.html", "w", encoding="utf-8").write(html)
subprocess.Popen([sys.executable, ROOT + "/tests/mock_relay.py", "8776"]); time.sleep(1)
fails = []; logs = []
def ok(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m); print("\n".join(logs[-5:]))
core = agent_core.AgentCore(logs.append, lambda k, d: None, lambda c: True, lambda n, s: (True, False))
core.set_relay("http://127.0.0.1:8776", "sb_publishable_test"); core.start()
os.makedirs(tmp + "/proj/HW1/to_submit"); open(tmp + "/proj/HW1/to_submit/report.pdf", "wb").write(b"%PDF1"); open(tmp + "/proj/HW1/to_submit/notes.txt", "w").write("x")
core.store.d["projects_dir"] = tmp + "/proj"; core.store.d["rules"]["default"] = {"ext": ["pdf"], "required": ["report.pdf"]}
import atexit
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    pg = b.new_context(viewport={"width": 390, "height": 844}).new_page(); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e))); pg.goto("file://" + tmp + "/page.html")
    _, pa = core.start_pairing(); pg.fill("#pairIn", pa); pg.click("#btnPair")
    pg.wait_for_selector("#vPin:not(.hide)", timeout=30000); pg.click("#btnPinSkip"); pg.wait_for_selector("#vMain:not(.hide)")
    pg.click("nav button[data-k=Study]"); pg.wait_for_function("document.getElementById('stMsg').textContent.includes('مفيش')", timeout=30000); ok(True, "Study tab opens and loads (empty list)")
    pg.fill("#stTitle", "Quiz 12 CSC214"); pg.fill("#stDue", "2026-12-10 10:00"); pg.click("#btnStAdd")
    pg.wait_for_function("document.getElementById('stList').children.length == 1", timeout=30000); t = pg.inner_text("#stList"); ok("Quiz 12" in t and "2026-12-10 10:00" in t, "added deadline shows in list: " + t.replace("\n", " "))
    pg.fill("#stTitle", "x"); pg.fill("#stDue", "garbage"); pg.click("#btnStAdd"); pg.wait_for_function("document.getElementById('stMsg').className.includes('warn')", timeout=30000); ok(True, "bad date shows a warning: " + pg.inner_text("#stMsg"))
    pg.click("#btnDue"); pg.wait_for_function("document.getElementById('stMsg').textContent.length > 0", timeout=30000); pg.wait_for_function("!document.getElementById('btnDue').disabled", timeout=30000); ok(True, "due-soon button works")
    pg.screenshot(path="/downloads/s_study.png")
    pg.fill("#dlName", "HW1"); pg.click("#btnDlCheck")
    try: pg.wait_for_function("document.getElementById('dlMsg').textContent.length > 0", timeout=12000)
    except Exception: print("\n".join(logs[-8:])); raise
    m = pg.inner_text("#dlMsg"); ok("❌" in m and "extension" in m, "delivery check shows problem for notes.txt: " + m)
    os.remove(tmp + "/proj/HW1/to_submit/notes.txt"); pg.wait_for_function("!document.getElementById('btnDlCheck').disabled"); pg.click("#btnDlCheck"); pg.wait_for_function("document.getElementById('dlMsg').textContent.includes('✅')", timeout=30000); ok(True, "after removing it: all rules pass")
    pg.wait_for_function("!document.getElementById('btnDlCheck').disabled"); pg.click("nav button[data-k=Study]"); pg.wait_for_function("document.getElementById('stList').children.length >= 1", timeout=30000)
    pg.once("dialog", lambda d: d.accept()); pg.click("#stList .row button:last-child"); pg.wait_for_function("document.getElementById('stMsg').textContent.includes('مفيش')", timeout=30000); ok(True, "delete (with confirm) empties the list")
    ok(not errs, "no JS errors " + str(errs)); b.close()
print("FAILS", fails); os._exit(1 if fails else 0)
