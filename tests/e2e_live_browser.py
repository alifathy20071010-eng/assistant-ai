# Live screen browser e2e (recreated suite): phone Live tab against agent_core with a fake input driver
# and a fake screenshot. Covers: view stream, control stream, frame updates, mouse click, keyboard text,
# quality switch, stop, and the power buttons (lock, restart + cancel).
import os, sys, time, subprocess, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp()
SHOT = tmp + "/fake_shot.png"

from PIL import Image, ImageDraw

def make_shot(color):
    im = Image.new("RGB", (1000, 500), color)
    d = ImageDraw.Draw(im); d.rectangle([50, 50, 300, 200], outline=(255, 255, 255), width=4)
    im.save(SHOT)

make_shot((20, 60, 120))
os.environ["ASSISTANT_AI_HOME"] = tmp + "/pc"; os.environ["ASSISTANT_AI_INPUT"] = "fake"
os.environ["ASSISTANT_AI_FAKE_SCREEN"] = "1000x500"; os.environ["ASSISTANT_AI_FAKE_SHOT"] = SHOT
from playwright.sync_api import sync_playwright
import agent_core, inputdrv
agent_core.POLL_SEC = 0.5; agent_core.HEARTBEAT_SEC = 3
subprocess.run(["python3", ROOT + "/web/build_web.py"], stdout=subprocess.DEVNULL)
html = open(ROOT + "/web/index.html", encoding="utf-8").read().replace("connect-src https://*.supabase.co", "connect-src http://127.0.0.1:8777").replace("script-src 'unsafe-inline'", "script-src 'unsafe-inline' 'unsafe-eval'")
open(tmp + "/page.html", "w", encoding="utf-8").write(html)
subprocess.Popen([sys.executable, ROOT + "/tests/mock_relay.py", "8777"]); time.sleep(1)
fails = []; logs = []
def ok(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m); print("\n".join(logs[-8:]))
core = agent_core.AgentCore(logs.append, lambda k, d: None, lambda c: True, lambda n, s: (True, False))
core.set_relay("http://127.0.0.1:8777", "sb_publishable_test"); core.start()
drv = inputdrv.driver()
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    pg = b.new_context(viewport={"width": 390, "height": 844}).new_page(); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.on("dialog", lambda d: d.accept())
    pg.goto("file://" + tmp + "/page.html")
    _, pa = core.start_pairing(); pg.fill("#pairIn", pa); pg.click("#btnPair")
    pg.wait_for_selector("#vPin:not(.hide)", timeout=30000); pg.click("#btnPinSkip"); pg.wait_for_selector("#vMain:not(.hide)")
    pg.click("nav button[data-k=Live]"); pg.wait_for_selector("#tLive:not(.hide)")
    ok(True, "Live tab opens")

    # --- view-only stream
    pg.select_option("#liveMode", "view"); pg.click("#btnLive")
    pg.wait_for_selector("#liveBox:not(.hide)", timeout=30000)
    pg.wait_for_function("document.getElementById('liveImg').src.startsWith('blob:')", timeout=30000)
    ok(True, "view stream starts, first frame shown")
    st = pg.inner_text("#liveState"); ok("مشاهدة" in st, "view mode indicator: " + st)
    ok(pg.eval_on_selector("#liveMouse", "e => e.classList.contains('hide')"), "mouse bar hidden in view mode")
    pg.click("#liveBox", position={"x": 120, "y": 60}); time.sleep(1)
    ok("تحكم كامل" in pg.inner_text("#liveMsg"), "tap in view mode explains control is off: " + pg.inner_text("#liveMsg"))
    pg.wait_for_function("document.getElementById('liveStat').textContent.includes('KB/frame')", timeout=30000)
    ok(True, "live stats line fills in: " + pg.inner_text("#liveStat"))
    # change the screen content -> a fresh (non-keepalive) frame must arrive
    n0 = pg.evaluate("window.__fc || 0")
    pg.evaluate("() => { const li = document.getElementById('liveImg'); window.__fc = 0; new MutationObserver(() => window.__fc++).observe(li, {attributes: true, attributeFilter: ['src']}); }")
    time.sleep(1); make_shot((140, 30, 30))
    pg.wait_for_function("window.__fc >= 1", timeout=30000); ok(True, "screen change pushes a new frame")
    pg.click("#btnLive"); pg.wait_for_function("document.getElementById('liveBox').classList.contains('hide')", timeout=30000)
    ok("انتهى" in pg.inner_text("#liveStat"), "stop ends the stream: " + pg.inner_text("#liveStat"))

    # --- control stream
    drv.calls.clear()
    pg.select_option("#liveMode", "control"); pg.click("#btnLive")
    pg.wait_for_function("document.getElementById('liveImg').src.startsWith('blob:')", timeout=30000)
    st = pg.inner_text("#liveState"); ok("تحكم" in st, "control mode indicator: " + st)
    pg.wait_for_selector("#liveTools:not(.hide)")
    pg.click("#liveBox", position={"x": 150, "y": 80})
    pg.wait_for_function("true", timeout=1000); time.sleep(2)
    c = list(drv.calls); ok(any(x[0] == "click" and x[1] == "left" for x in c) and any(x[0] == "move" for x in c), "tap on the screen reaches the input driver: " + str(c[:6]))
    drv.calls.clear()
    pg.click("#btnKb"); pg.type("#liveType", "hi", delay=60)
    time.sleep(2)
    c = list(drv.calls); ok(("text", "h") in c and ("text", "i") in c, "keyboard text reaches the input driver: " + str(c[:6]))
    pg.select_option("#liveQ", "sharp"); time.sleep(1); ok(not errs, "quality switch without JS errors")

    # --- on-screen mouse buttons (act at the last touched point)
    pg.wait_for_selector("#liveMouse:not(.hide)")
    drv.calls.clear()
    pg.click("#mRight"); time.sleep(1.5)
    ok(("click", "right", 1) in drv.calls, "right-click button: " + str(drv.calls))
    drv.calls.clear()
    pg.click("#mDbl"); time.sleep(1.5)
    ok(("click", "left", 2) in drv.calls, "double-click button: " + str(drv.calls))
    drv.calls.clear()
    pg.click("#mScrD"); time.sleep(1.5)
    ok(any(c[0] == "scroll" and c[1] == 360 for c in drv.calls), "scroll-down button: " + str(drv.calls))
    drv.calls.clear()
    pg.click("#mDrag"); time.sleep(1.5)
    ok(("down", "left") in drv.calls and pg.inner_text("#mDrag").startswith("✋"), "drag button holds the mouse down: " + str(drv.calls))
    drv.calls.clear()
    pg.click("#mDrag"); time.sleep(1.5)
    ok(("up", "left") in drv.calls and pg.inner_text("#mDrag") == "سحب", "drag button releases: " + str(drv.calls))
    drv.calls.clear()
    # drag-hold mode: finger moves only move the pointer, taps never click, other buttons explain
    pg.click("#mDrag"); time.sleep(1.5)
    ok(("down", "left") in drv.calls, "drag hold down again")
    drv.calls.clear()
    pg.locator("#liveBox").scroll_into_view_if_needed(); time.sleep(0.5)
    bb = pg.locator("#liveBox").bounding_box()
    pg.mouse.move(bb["x"] + 80, bb["y"] + 60); pg.mouse.down(); pg.mouse.move(bb["x"] + 160, bb["y"] + 120, steps=4); pg.mouse.up(); time.sleep(1.5)
    ok(any(c[0] == "move" for c in drv.calls) and not any(c[0] in ("click", "down", "up") for c in drv.calls), "finger move during hold only moves: " + str(drv.calls))
    drv.calls.clear()
    pg.click("#liveBox", position={"x": 200, "y": 120}); time.sleep(1.5)
    ok(not any(c[0] == "click" for c in drv.calls), "tap during hold never clicks: " + str(drv.calls))
    ok("إفلات" in pg.inner_text("#liveMsg"), "tap during hold explains: " + pg.inner_text("#liveMsg"))
    drv.calls.clear()
    pg.click("#mRight"); time.sleep(1)
    ok(not drv.calls and "إفلات" in pg.inner_text("#liveMsg"), "other buttons blocked during hold with hint: " + str(drv.calls))
    # stopping the stream with the button held releases it on the PC
    pg.click("#btnLive"); pg.wait_for_function("document.getElementById('liveBox').classList.contains('hide')", timeout=30000)
    time.sleep(1.5)
    ok(("up", "left") in drv.calls, "stopping the stream releases the held button: " + str(drv.calls))
    drv.calls.clear()
    # restart control mode for the remaining checks
    pg.click("#btnLive"); pg.wait_for_selector("#liveBox:not(.hide)", timeout=30000); time.sleep(2)
    ok(pg.inner_text("#liveState").strip().endswith("تحكم"), "control stream restarted")
    pg.screenshot(path="/downloads/s_live.png")
    pg.click("#btnLive"); pg.wait_for_function("document.getElementById('liveBox').classList.contains('hide')", timeout=30000); ok(True, "control stream stops cleanly")

    # --- power buttons
    drv.calls.clear()
    pg.click("#pwLock")   # the page runs one guarded action at a time: wait for each reply before the next click
    pg.wait_for_function("document.getElementById('pwMsg').textContent.includes('Locked')", timeout=30000)
    time.sleep(1); ok(("power", "lock") in drv.calls, "lock button locks the PC: " + pg.inner_text("#pwMsg"))
    drv.calls.clear()
    pg.click("#pwRestart")   # confirm() accepted by the dialog handler
    pg.wait_for_function("document.getElementById('pwMsg').textContent.includes('30')", timeout=30000)
    time.sleep(1); ok(("power", "restart") in drv.calls, "restart (confirmed) starts the countdown: " + pg.inner_text("#pwMsg"))
    pg.click("#pwCancel"); pg.wait_for_function("document.getElementById('pwMsg').textContent.includes('ancel')", timeout=30000)
    time.sleep(1); ok(("power", "cancel") in drv.calls, "cancel aborts the pending restart: " + pg.inner_text("#pwMsg"))
    ok(not core.live_active(), "no live sessions left on the PC core")
    ok(not errs, "no JS errors " + str(errs)); b.close()
print("FAILS", fails); os._exit(1 if fails else 0)
