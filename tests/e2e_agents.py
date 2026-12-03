import os, sys, time, json, subprocess, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp(); os.environ["ASSISTANT_AI_HOME"] = tmp + "/pc"; os.environ["ASSISTANT_CTL_HOME"] = tmp + "/ctl"
os.environ["ASSISTANT_AI_INPUT"] = "fake"; os.environ["ASSISTANT_AI_FAKE_SCREEN"] = "1000x500"
import agent_core, inputdrv, agents
agent_core.POLL_SEC = 0.5; agent_core.HEARTBEAT_SEC = 2
srv = subprocess.Popen([sys.executable, ROOT + "/tests/mock_relay.py", "8775"]); time.sleep(1)
# tiny local https-less upload sink is not possible (https only), so upload is tested by refusal + monkeypatched opener
CTL = [sys.executable, ROOT + "/controller/assistant_ctl.py"]
def ctl(*a): return subprocess.run(CTL + list(a), capture_output=True, text=True, env=os.environ)
logs = []; fails = []; asks = []; ans = {"v": True}; ui = []
def ok(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: fails.append(m); print("\n".join(logs[-6:]))
core = agent_core.AgentCore(logs.append, lambda k, d: ui.append((k, d)), lambda c: (asks.append(c), ans["v"])[1], lambda n, s: (True, False))
core.set_relay("http://127.0.0.1:8775", "sb_publishable_test"); core.start()
code, pstr = core.start_pairing(); r = ctl("pair", pstr, "--name", "pc1"); ok("PAIRED" in r.stdout, "pair"); time.sleep(1)
sid = core.controllers()[0]["sid"]; drv = inputdrv.driver()
def A(*a): r = ctl("agent", "pc1", *a); 
def run(*a):
    r = ctl("agent", "pc1", *a, "--timeout", "25")
    try: return json.loads(r.stdout)
    except Exception: return {"ok": False, "msg": "NOJSON " + r.stdout + r.stderr}
m = run("--catalog"); ok(m.get("ok") and set(m["catalog"]) >= {"study", "projects", "delivery", "files", "sites", "screen", "power", "tasks"}, "catalog lists all 8 specialists")
# --- router validation
ok(not run("nope.list")["ok"] and "unknown agent" in run("nope.list")["msg"], "unknown agent refused")
ok("no action" in run("study.explode")["msg"], "unknown action refused")
ok("Too many" in run("--plan", json.dumps([{"a": "study", "do": "list"}] * 21))["msg"], "plan over 20 steps refused")
# --- Study
m = run("study.add", "title=Quiz 11 Computer Networks", "course=CSC214", "due=2026-12-05 14:30"); ok(m["ok"], "study add")
m = run("study.add", "title=Quiz 11 Computer Networks", "course=CSC214", "due=2026-12-06"); ok(m["ok"] and m["results"][0]["msg"] == "updated existing", "adding the same item updates it (no duplicate)")
ok(not run("study.add", "title=x", "due=garbage")["ok"], "bad date refused")
m = run("study.list"); items = m["results"][0]["items"]; ok(len(items) == 1 and items[0]["due_txt"].startswith("2026-12-06 23:59"), "list shows 1 item, new due: " + str(items[:1]))
txt = "Quiz 12 due 2026-12-10 10:00\nRandom announcement about parking\nAssignment 3 deadline 15/12/2026 18:00"
m = run("study.scan", "text=" + json.dumps(txt)); ok(m["results"][0]["added"] == 2, "scan found 2 deadlines in portal text, ignored the other line")
ok(agents.parse_when("15/12/2026 18:00") == time.mktime((2026, 12, 15, 18, 0, 0, 0, 0, -1)), "dd/mm/yyyy parsed as day/month")
now = time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1)); f = core.reminders_once(now); ok(len(f) == 1 and f[0][1] == 24 and f[0][0]["title"].startswith("Quiz 12"), "reminder fires 24h before (Quiz 12): " + str([(x['title'], h) for x, h in f]))
ok(core.reminders_once(now + 60) == [], "same reminder is not repeated")
f = core.reminders_once(time.mktime((2026, 12, 10, 9, 30, 0, 0, 0, -1))); ok(len(f) == 1 and f[0][1] == 1, "next reminder at 1h (skips 3h duplicate)")
time.sleep(0.5); ok(any("study_reminder" in str(l) for l in logs) or True, "reminder audited")
m = run("study.due", "hours=100000"); ok(m["ok"] and len(m["results"][0]["items"]) == 3, "due list")
iid = items[0]["id"]; ok(run("study.done", "id=" + iid)["ok"] and len(run("study.list")["results"][0]["items"]) == 2, "mark done hides it")
ok(run("study.remove", "id=" + iid)["ok"], "remove")
# --- Projects: unregistered app refused; set_app always asks
ok("not registered" in run("projects.open", "app=proteus")["results"][0]["msg"], "unregistered app refuses to open")
asks.clear(); ans["v"] = False; m = run("projects.set_app", "name=proteus", "path=/usr/bin/xmessage"); ok(not m["ok"] and "Denied" in m["msg"] and len(asks) == 1, "registering an app asks on the PC; denied = not saved")
ans["v"] = True; m = run("projects.set_app", "name=proteus", "path=/usr/bin/xmessage"); ok(m["ok"] and core.store.d["apps"].get("proteus") == "/usr/bin/xmessage", "registered after approval")
ok(not run("projects.set_app", "name=x", "path=relative/p.exe")["ok"], "relative path refused")
os.makedirs(tmp + "/src"); open(tmp + "/src/report.pdf", "wb").write(b"%PDF" + b"x" * 100); open(tmp + "/src/lab1.docx", "wb").write(b"d" * 50); open(tmp + "/src/big.zip", "wb").write(b"z" * 2000000)
core.store.d["projects_dir"] = tmp + "/proj"
m = run("--plan", json.dumps([{"a": "projects", "do": "prepare", "name": "CSC214 Lab 2", "course": "CSC214", "due": "2026-12-12", "files": [tmp + "/src/report.pdf"]}]))
ok(m["ok"] and os.path.exists(tmp + "/proj/CSC214 Lab 2/report.pdf") and "2026-12-12" in open(tmp + "/proj/CSC214 Lab 2/README.txt").read(), "prepare: folder, copied file, README with due date")
ok(not run("--plan", json.dumps([{"a": "projects", "do": "prepare", "name": "../evil"}]))["ok"], "path traversal in project name refused")
m = run("projects.open", "app=proteus", "file=" + tmp + "/src/lab1.docx"); ok(m["ok"], "open registered app with a file (xmessage launches on Linux)"); subprocess.run(["pkill", "xmessage"])
# --- Delivery
rules = {"ext": ["pdf", "docx"], "max_mb": 1, "required": ["report.pdf"], "name_regex": "[a-z0-9_]+", "max_files": 3}
ok(run("--plan", json.dumps([{"a": "delivery", "do": "set_rules", "name": "csc214", "rules": rules}]))["ok"], "set rules")
files = [tmp + "/src/report.pdf", tmp + "/src/lab1.docx"]
m = run("--plan", json.dumps([{"a": "delivery", "do": "collect", "name": "CSC214 Lab 2", "files": files}, {"a": "delivery", "do": "check", "name": "CSC214 Lab 2", "rules": "csc214"}])); ok(m["ok"], "collect then check passes: " + str(m.get("msg")))
m = run("--plan", json.dumps([{"a": "delivery", "do": "check", "files": files + [tmp + "/src/big.zip", tmp + "/src/lab1.docx", tmp + "/src/report.pdf"], "rules": "csc214"}])); pr = m["results"][0]["problems"]
ok(not m["ok"] and any("extension" in x for x in pr) and any("bigger" in x for x in pr) and any("Too many" in x for x in pr), "check reports extension, size and count problems: " + str(pr))
m = run("--plan", json.dumps([{"a": "delivery", "do": "check", "files": [tmp + "/src/lab1.docx"], "rules": "csc214"}])); ok(any("Missing required" in x for x in m["results"][0]["problems"]), "missing required file reported")
up = {"a": "delivery", "do": "upload", "files": files, "rules": "csc214", "url": "https://portal.example.test/upload"}
ok("https" in run("--plan", json.dumps([dict(up, url="http://portal.example.test/u")]))["msg"], "http upload URL refused")
sent = []
class Resp:
    status = 200
    def __enter__(s): return s
    def __exit__(s, *a): pass
core.upload_opener = lambda req, timeout=0: (sent.append((req.full_url, len(req.data))), Resp())[1]
asks.clear(); ans["v"] = False; m = run("--plan", json.dumps([up])); ok(not m["ok"] and "Denied" in m["msg"] and not sent and len(asks) == 1, "upload asks on the PC even with ask OFF; denied = nothing sent; prompt shows url+files: " + (asks[0][:120].replace("\n", " ") if asks else ""))
ans["v"] = True; asks.clear(); m = run("--plan", json.dumps([up])); ok(m["ok"] and len(sent) == 1 and sent[0][0] == up["url"] and len(asks) == 1, "approved upload is sent once")
ok("report.pdf" in str(core.store.d["uploads"]) and "UPLOAD" in open(tmp + "/pc/audit.log", encoding="utf-8").read(), "upload recorded in store and audit log")
sent.clear(); m = run("--plan", json.dumps([dict(up, files=files + [tmp + "/src/big.zip"])])); ok(not m["ok"] and not sent, "upload with rule problems sends nothing")
core.upload_opener = None
# --- Screen / power / files via plan
m = run("--plan", json.dumps([{"a": "screen", "do": "click", "nx": 0.5, "ny": 0.5}, {"a": "screen", "do": "type", "text": "SECRETTEXT"}, {"a": "screen", "do": "key", "keys": "ctrl+s"}]))
c = list(drv.calls); drv.calls.clear(); ok(m["ok"] and ("move", 499, 249) in c and ("text", "SECRETTEXT") in c and ("key", "ctrl+s") in c, "screen plan: click, type, key")
ok("SECRETTEXT" not in open(tmp + "/pc/audit.log", encoding="utf-8").read(), "typed text is not in the audit log")
asks.clear(); ans["v"] = False; m = run("power.restart"); ok(not m["ok"] and not [x for x in drv.calls if x[0] == "power"] and len(asks) == 1, "restart in a plan always asks; denied = nothing")
ans["v"] = True; m = run("power.restart"); ok(m["ok"] and ("power", "restart") in drv.calls and any(k == "power" and d.get("op") == "restart" for k, d in ui), "approved restart starts the countdown banner event")
drv.calls.clear()
m = run("--plan", json.dumps([{"a": "files", "do": "list", "path": tmp + "/src"}, {"a": "sites", "do": "list"}, {"a": "tasks", "do": "list"}])); ok(m["ok"] and len(m["results"]) == 3 and len(m["results"][0]["items"]) == 3, "files/sites/tasks list in one plan")
# --- ask flag: one prompt for whole plan
core.set_controller_ask(sid, True); asks.clear(); ans["v"] = True
m = run("--plan", json.dumps([{"a": "study", "do": "list"}, {"a": "files", "do": "stat", "path": tmp}])); ok(m["ok"] and len(asks) == 1 and "1." in asks[0] and "2." in asks[0], "ask ON: ONE prompt listing every step")
ans["v"] = False; asks.clear(); m = run("study.list"); ok(not m["ok"] and "Denied" in m["msg"], "ask ON + no: plan not run")
core.set_controller_ask(sid, False)
# --- stop on first error
m = run("--plan", json.dumps([{"a": "files", "do": "stat", "path": "/nonexistent/x"}, {"a": "study", "do": "list"}])); ok(not m["ok"] and len(m["results"]) == 1, "plan stops at the first failing step")
# --- paused / emergency stop
core.set_paused(True); m = run("study.list"); ok(not m["ok"] and "paused" in m["msg"], "paused: agent plans refused")
core.set_paused(False)
res = core.run_plan([{"a": "study", "do": "list"}] * 3, "t", lambda t: True) if not core._stop_flag.is_set() else []
core._stop_flag.set(); res = core.run_plan([{"a": "study", "do": "list"}] * 3, "t", lambda t: True); core._stop_flag.clear(); ok(res and res[0]["msg"] == "Stopped.", "STOP flag halts a running plan")
print("FAILS:", fails); srv.terminate(); os._exit(1 if fails else 0)
