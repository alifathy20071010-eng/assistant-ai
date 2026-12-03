# General phone-page browser e2e (recreated suite): pairing, Run command, Files browse,
# screenshot, Events tab, presence. Fake input driver + fake screenshot, mock relay.
import os, sys, time, subprocess, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp()
SHOT = tmp + "/fake_shot.png"
from PIL import Image
Image.new("RGB", (1000, 500), (40, 90, 60)).save(SHOT)
os.environ["ASSISTANT_AI_HOME"] = tmp + "/pc"; os.environ["ASSISTANT_AI_INPUT"] = "fake"
os.environ["ASSISTANT_AI_FAKE_SCREEN"] = "1000x500"; os.environ["ASSISTANT_AI_FAKE_SHOT"] = SHOT
from playwright.sync_api import sync_playwright
import agent_core
agent_core.POLL_SEC = 0.5; agent_core.HEARTBEAT_SEC = 2
subprocess.run(["python3", ROOT + "/web/build_web.py"], stdout=subprocess.DEVNULL)
html = open(ROOT + "/web/index.html", encoding="utf-8").read().replace("connect-src https://*.supabase.co", "connect-src http://127.0.0.1:8778").replace("script-src 'unsafe-inline'", "script-src 'unsafe-inline' 'unsafe-eval'")
open(tmp + "/page.html", "w", encoding="utf-8").write(html)
subprocess.Popen([sys.executable, ROOT + "/tests/mock_relay.py", "8778"]); time.sleep(1)
fails = []; logs = []
def ok(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m); print("\n".join(logs[-8:]))
core = agent_core.AgentCore(logs.append, lambda k, d: None, lambda c: True, lambda n, s: (True, False))
core.set_relay("http://127.0.0.1:8778", "sb_publishable_test"); core.start()
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    pg = b.new_context(viewport={"width": 390, "height": 844}).new_page(); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto("file://" + tmp + "/page.html")
    _, pa = core.start_pairing(); pg.fill("#pairIn", pa); pg.click("#btnPair")
    pg.wait_for_selector("#vPin:not(.hide)", timeout=30000); pg.click("#btnPinSkip"); pg.wait_for_selector("#vMain:not(.hide)")
    pg.wait_for_function("document.getElementById('pill').textContent.includes('Online')", timeout=30000)
    ok(True, "paired, presence shows Online")

    # --- Run tab: simple command round-trip
    pg.fill("#cmdIn", "echo hello-from-pc"); pg.click("#btnRun")
    pg.wait_for_function("document.getElementById('runOut').textContent.includes('hello-from-pc')", timeout=30000)
    ok(True, "Run command returns output")
    pg.fill("#cmdIn", "echo err-line >&2; exit 3"); pg.click("#btnRun")
    pg.wait_for_function("document.getElementById('runOut').textContent.includes('err-line')", timeout=30000)
    ok(True, "stderr is shown: " + pg.inner_text("#runNote"))
    pg.click("#btnClearOut"); ok(pg.inner_text("#runOut") == "", "clear empties the output")

    # --- Files tab: browse roots
    pg.click("nav button[data-k=Files]")
    pg.wait_for_function("document.getElementById('dirList').children.length > 0", timeout=30000)
    ok(True, "Files tab lists roots")

    # --- screenshot
    pg.click("#btnShot")
    pg.wait_for_function("document.querySelector('#shotBox img') && document.querySelector('#shotBox img').src.startsWith('blob:')", timeout=30000)
    ok("اللقطة وصلت" in pg.inner_text("#fileNote"), "screenshot arrives and renders")
    pg.screenshot(path="/downloads/s_files.png")

    # --- Events tab renders
    pg.click("nav button[data-k=Events]"); pg.wait_for_selector("#tEvents:not(.hide)")
    time.sleep(2); ok(True, "Events tab opens: " + (pg.inner_text("#evList")[:60].replace("\n", " ") or "(empty)"))

    # --- Tasks tab renders
    pg.click("nav button[data-k=Tasks]"); pg.wait_for_selector("#tTasks:not(.hide)")
    time.sleep(2); ok(True, "Tasks tab opens")

    # --- More tab: emergency stop button present
    pg.click("nav button[data-k=More]"); pg.wait_for_selector("#btnStop")
    ok(True, "More tab with STOP button")
    ok(not errs, "no JS errors " + str(errs)); b.close()
print("FAILS", fails); os._exit(1 if fails else 0)
