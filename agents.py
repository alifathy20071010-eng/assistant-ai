"""Assistant.AI multi-agent layer (3.5.0-dev). Rules-based router + specialists. No AI key needed.

A request is {"type":"agent","id":..,"plan":[{"a":"study","do":"list"}, ...]} (or a single step: "a"+"do"+args).
Every step goes through the same safety rules as before: paused, the controller's ask flag, audit log, STOP.
Specialists never call each other. Only the router runs steps (max 20, 5 min). A plan is shown ONCE to the PC user
when the ask flag is on, and anything marked "always" (upload, delete, power restart/shutdown) asks every time.
"""
import os, re, sys, json, time, shutil, threading, datetime, mimetypes, uuid, urllib.request, urllib.parse
from pathlib import Path
import inputdrv

MAX_STEPS = 20
MAX_SECONDS = 300
MAX_RESULT = 6000
DATE_RE = [re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{2}))?"), re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2}):(\d{2}))?")]
KW = re.compile(r"(quiz|assignment|deadline|due|exam|midterm|project|lab|sheet|كويز|واجب|تسليم|امتحان|ميعاد)", re.I)


def parse_when(s):
    """'2026-12-05 14:30' / '2026-12-05' / '5/12/2026 14:30' (day/month/year) -> epoch seconds (local time) or None."""
    s = str(s or "")
    for i, rx in enumerate(DATE_RE):
        m = rx.search(s)
        if not m: continue
        g = m.groups()
        try:
            y, mo, d = (int(g[0]), int(g[1]), int(g[2])) if i == 0 else (int(g[2]), int(g[1]), int(g[0]))
            hh, mm = (int(g[3]), int(g[4])) if g[3] else (23, 59)
            return datetime.datetime(y, mo, d, hh, mm).timestamp()
        except ValueError:
            return None
    return None


def _res(ok, msg="", **kw):
    return dict(ok=ok, msg=msg, **kw)


class Store:
    def __init__(self, dirpath):
        self.f = Path(dirpath) / "agents.json"; self.lock = threading.Lock()
        try: self.d = json.loads(self.f.read_text(encoding="utf-8"))
        except Exception: self.d = {}
        for k, v in (("study", []), ("apps", {}), ("projects", {}), ("rules", {}), ("uploads", [])): self.d.setdefault(k, v)

    def save(self):
        with self.lock:
            tmp = self.f.with_suffix(".tmp"); tmp.write_text(json.dumps(self.d, ensure_ascii=False, indent=1), encoding="utf-8"); os.replace(tmp, self.f)


class AgentsMixin:
    def agents_init(self):
        self.store = Store(self.dir)
        self._ag_stop = threading.Event(); self._ag_busy = False
        self.SPECIALISTS = {
            # name: {action: (function, risk)}; risk "ask" = covered by the plan approval, "always" = asks every time
            "study": {"list": (self._st_list, "ask"), "add": (self._st_add, "ask"), "remove": (self._st_remove, "ask"), "done": (self._st_done, "ask"),
                      "scan": (self._st_scan, "ask"), "due": (self._st_due, "ask")},
            "projects": {"apps": (self._pj_apps, "ask"), "set_app": (self._pj_set_app, "always"), "open": (self._pj_open, "ask"),
                         "prepare": (self._pj_prepare, "ask"), "list": (self._pj_list, "ask")},
            "delivery": {"rules": (self._dl_rules, "ask"), "set_rules": (self._dl_set_rules, "ask"), "collect": (self._dl_collect, "ask"),
                         "check": (self._dl_check, "ask"), "upload": (self._dl_upload, "always")},
            "files": {"list": (self._fl_list, "ask"), "stat": (self._fl_stat, "ask")},
            "sites": {"list": (self._sx_list, "ask"), "check": (self._sx_check, "ask")},
            "screen": {"click": (self._sc_click, "ask"), "type": (self._sc_type, "ask"), "key": (self._sc_key, "ask"), "size": (self._sc_size, "ask")},
            "power": {"lock": (self._pw_lock, "ask"), "restart": (self._pw_restart, "always"), "shutdown": (self._pw_shutdown, "always")},
            "tasks": {"list": (self._tk_list, "ask")},
        }

    def agents_start(self):
        self.agents_init()
        threading.Thread(target=self._reminder_loop, daemon=True).start()

    def agent_catalog(self):
        return {a: sorted(x) for a, x in self.SPECIALISTS.items()}

    # ---------------- router ----------------
    def _normalize_plan(self, m):
        plan = m.get("plan")
        if plan is None and m.get("a"): plan = [{k: v for k, v in m.items() if k not in ("type", "id", "plan")}]
        if not isinstance(plan, list) or not plan: raise ValueError("Empty plan.")
        if len(plan) > MAX_STEPS: raise ValueError(f"Too many steps (max {MAX_STEPS}).")
        out = []
        for i, st in enumerate(plan, 1):
            if not isinstance(st, dict): raise ValueError(f"Step {i} is not an object.")
            a, do = str(st.get("a", "")).lower(), str(st.get("do", "")).lower()
            if a not in self.SPECIALISTS: raise ValueError(f"Step {i}: unknown agent '{a}'.")
            if do not in self.SPECIALISTS[a]: raise ValueError(f"Step {i}: agent '{a}' has no action '{do}'.")
            out.append(dict(st, a=a, do=do))
        return out

    @staticmethod
    def _describe(st):
        args = {k: v for k, v in st.items() if k not in ("a", "do")}
        if st["a"] == "screen" and st["do"] == "type": args = {"chars": len(str(st.get("text", "")))}
        return f"{st['a']}.{st['do']} " + json.dumps(args, ensure_ascii=False)[:160]

    def run_plan(self, plan, who, consent, always_ok=None):
        """Router core. consent(text)->bool. Returns list of step results. Stops at first error, STOP, or limits."""
        self._ag_stop.clear(); t0 = time.time(); results = []
        asked = False
        for i, st in enumerate(plan, 1):
            if self._stop_flag.is_set() or self._ag_stop.is_set(): results.append(_res(False, "Stopped.", step=i)); break
            if self.st["paused"]: results.append(_res(False, "Remote control is paused on the PC.", step=i)); break
            if time.time() - t0 > MAX_SECONDS: results.append(_res(False, "Plan time limit reached.", step=i)); break
            fn, risk = self.SPECIALISTS[st["a"]][st["do"]]
            if risk == "always":
                if not consent(f"[{who}] خطوة حساسة / sensitive step {i}/{len(plan)}:\n{self._describe(st)}\n\nتسمح؟"):
                    self.audit(f"AGENT step DENIED: {self._describe(st)}"); results.append(_res(False, "Denied by the PC user.", step=i)); break
            self.audit(f"AGENT {who}: step {i}/{len(plan)} {self._describe(st)}")
            try:
                r = fn(st)
            except Exception as e:
                r = _res(False, f"{type(e).__name__}: {e}")
            r = dict(r); r["step"] = i; r["a"] = st["a"]; r["do"] = st["do"]
            s = json.dumps(r, ensure_ascii=False)
            if len(s) > MAX_RESULT: r = _res(r.get("ok", False), (r.get("msg") or "")[:300], step=i, a=st["a"], do=st["do"], truncated=True)
            results.append(r)
            if not r.get("ok"): break
        return results

    def _agent_msg(self, p, m):
        cid = m.get("id")
        def reply(ok, msg="", **kw): self._reply(p, "agent_reply", cid, ok=ok, msg=msg, **kw)
        if self.st["paused"]: return reply(False, "Remote control is paused on the PC.")
        if m.get("catalog"): return reply(True, "", catalog=self.agent_catalog())
        try: plan = self._normalize_plan(m)
        except ValueError as e: return reply(False, str(e))
        if self._ag_busy: return reply(False, "Another plan is still running.")
        who = p.get("ctl_name") or "controller"
        self._ag_busy = True
        try:
            steps = "\n".join(f"{i}. {self._describe(s)}" for i, s in enumerate(plan, 1))
            self.audit(f"AGENT PLAN REQUEST ({who}): {len(plan)} steps")
            if self.needs_ask(p) and not self._consent(p, f"[خطة من {who} / plan from {who}]\n{steps}\n\nتسمح؟"):
                self.audit("Agent plan DENIED by user"); return reply(False, "Denied by the PC user.")
            res = self.run_plan(plan, who, lambda t: self._always_consent(t))
            ok = len(res) == len(plan) and all(r.get("ok") for r in res)
            reply(ok, "done" if ok else (res[-1].get("msg") if res else "failed"), results=res)
        finally:
            self._ag_busy = False

    def _always_consent(self, text):
        try: return bool(self.approve_cmd(text))
        except Exception: return False

    # ---------------- Study ----------------
    def _st_list(self, a):
        items = sorted(self.store.d["study"], key=lambda x: x.get("due") or 9e18)
        return _res(True, f"{len(items)} items", items=[dict(x, due_txt=self._fmt(x.get("due"))) for x in items if a.get("all") or not x.get("done")])

    @staticmethod
    def _fmt(ts): return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else ""

    def _st_add(self, a):
        title = str(a.get("title", "")).strip()[:120]
        if not title: return _res(False, "title is required")
        due = parse_when(a.get("due")) if a.get("due") else None
        if a.get("due") and due is None: return _res(False, "Could not read the due date. Use YYYY-MM-DD HH:MM.")
        for x in self.store.d["study"]:
            if x["title"].lower() == title.lower() and x.get("course") == a.get("course") and not x.get("done"):
                x["due"] = due or x.get("due"); self.store.save(); return _res(True, "updated existing", id=x["id"])
        x = {"id": uuid.uuid4().hex[:8], "title": title, "course": str(a.get("course", ""))[:60], "kind": str(a.get("kind", "task"))[:20], "due": due, "done": False, "reminded": [], "source": a.get("source", "manual")}
        self.store.d["study"].append(x); self.store.save(); return _res(True, "added", id=x["id"])

    def _find_study(self, a):
        for x in self.store.d["study"]:
            if x["id"] == str(a.get("id", "")): return x

    def _st_remove(self, a):
        x = self._find_study(a)
        if not x: return _res(False, "No such id")
        self.store.d["study"].remove(x); self.store.save(); return _res(True, "removed")

    def _st_done(self, a):
        x = self._find_study(a)
        if not x: return _res(False, "No such id")
        x["done"] = True; self.store.save(); return _res(True, "marked done")

    def _st_due(self, a):
        hours = float(a.get("hours", 48)); now = time.time()
        items = [dict(x, due_txt=self._fmt(x["due"])) for x in self.store.d["study"] if not x["done"] and x.get("due") and x["due"] - now <= hours * 3600]
        return _res(True, f"{len(items)} due within {hours:g}h", items=sorted(items, key=lambda x: x["due"]))

    def _st_scan(self, a):
        """Collect deadlines from text (portal/site-watch change text passed in) : lines with a keyword and a date."""
        text = str(a.get("text", "")); added = 0; seen = 0
        for line in text.splitlines():
            if not KW.search(line): continue
            seen += 1; due = parse_when(line)
            r = self._st_add({"title": re.sub(r"\s+", " ", line).strip()[:120], "due": self._fmt(due) if due else None, "course": a.get("course", ""), "source": "scan"})
            if r["ok"] and r["msg"] == "added": added += 1
        return _res(True, f"{seen} matching lines, {added} new", added=added)

    def _reminder_loop(self):
        while not self._quit.wait(60):
            try: self.reminders_once()
            except Exception as e: self.log(f"[agents] reminder error: {e}")

    def reminders_once(self, now=None):
        now = now or time.time(); fired = []
        for x in self.store.d["study"]:
            if x["done"] or not x.get("due"): continue
            left = x["due"] - now
            for h in (1, 3, 24):
                if 0 < left <= h * 3600:
                    if h not in x["reminded"]:
                        x["reminded"] = sorted({r for r in x["reminded"]} | {k for k in (1, 3, 24) if k >= h}); fired.append((x, h))
                    break
        if fired:
            self.store.save()
            for x, h in fired:
                self.audit(f"STUDY REMINDER: '{x['title']}' due in <= {h}h")
                try: self.ui_event("study", {"title": x["title"], "course": x.get("course", ""), "due": self._fmt(x["due"]), "hours": h})
                except Exception: pass
                self.event("study_reminder", title=x["title"], course=x.get("course", ""), due=self._fmt(x["due"]), hours=h)
        return fired

    # ---------------- Projects ----------------
    def _pj_apps(self, a):
        return _res(True, "", apps=dict(self.store.d["apps"]))

    def _pj_set_app(self, a):
        name = str(a.get("name", "")).strip().lower()[:30]; path = str(a.get("path", "")).strip()
        if not re.fullmatch(r"[a-z0-9_. -]+", name or "?"): return _res(False, "Bad app name.")
        if path and not os.path.isabs(path): return _res(False, "path must be a full path.")
        if path: self.store.d["apps"][name] = path
        else: self.store.d["apps"].pop(name, None)
        self.store.save(); return _res(True, "saved")

    def _launch(self, path, arg=None):
        if sys.platform.startswith("win"):
            if arg: __import__("ctypes").windll.shell32.ShellExecuteW(None, "open", path, '"%s"' % arg, None, 1)
            else: os.startfile(path)
        else:
            import subprocess; subprocess.Popen([path] + ([arg] if arg else []), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _pj_open(self, a):
        """Only apps the user registered (set_app, which always asks on the PC). Optional file to open with it."""
        name = str(a.get("app", "")).lower(); path = self.store.d["apps"].get(name)
        if not path: return _res(False, f"App '{name}' is not registered. Register it with projects.set_app (asks on the PC).")
        if not os.path.exists(path): return _res(False, "Registered path does not exist on this PC.")
        f = a.get("file")
        if f:
            f = os.path.abspath(str(f))
            if not os.path.exists(f): return _res(False, "File not found.")
        self._launch(path, f); return _res(True, f"opened {name}")

    def _proj_dir(self, name):
        base = Path(self.store.d.get("projects_dir") or (Path.home() / "Assistant.AI Projects"))
        if not re.fullmatch(r"[\w .-]{1,60}", name or ""): raise ValueError("Bad project name.")
        return base / name

    def _pj_prepare(self, a):
        """Create a project folder, copy given files in, write a README with the due date. Never overwrites."""
        d = self._proj_dir(str(a.get("name", ""))); d.mkdir(parents=True, exist_ok=True); copied = []
        for f in a.get("files") or []:
            src = Path(str(f))
            if not src.is_file(): return _res(False, f"Not a file: {src.name}")
            dst = d / src.name
            if dst.exists(): continue
            shutil.copy2(src, dst); copied.append(src.name)
        rd = d / "README.txt"
        if not rd.exists(): rd.write_text(f"{a.get('name')}\nCourse: {a.get('course', '')}\nDue: {a.get('due', '')}\nNotes: {a.get('notes', '')}\n", encoding="utf-8")
        self.store.d["projects"][str(a["name"])] = {"dir": str(d), "course": a.get("course", ""), "due": a.get("due", "")}; self.store.save()
        return _res(True, f"ready: {d}", dir=str(d), copied=copied)

    def _pj_list(self, a): return _res(True, "", projects=self.store.d["projects"])

    # ---------------- Delivery ----------------
    def _dl_rules(self, a): return _res(True, "", rules=self.store.d["rules"].get(str(a.get("name", "default")), {}))

    def _dl_set_rules(self, a):
        r = a.get("rules") or {}; clean = {}
        if "ext" in r: clean["ext"] = [str(e).lower().lstrip(".")[:8] for e in r["ext"]][:20]
        if "max_mb" in r: clean["max_mb"] = float(r["max_mb"])
        if "name_regex" in r: re.compile(str(r["name_regex"])); clean["name_regex"] = str(r["name_regex"])[:200]
        if "required" in r: clean["required"] = [str(x)[:100] for x in r["required"]][:30]
        if "max_files" in r: clean["max_files"] = int(r["max_files"])
        self.store.d["rules"][str(a.get("name", "default"))] = clean; self.store.save(); return _res(True, "saved", rules=clean)

    def _dl_collect(self, a):
        """Copy the listed files into a staging folder for the assignment."""
        d = self._proj_dir(str(a.get("name", ""))) / "to_submit"; d.mkdir(parents=True, exist_ok=True); got = []
        for f in a.get("files") or []:
            src = Path(str(f))
            if not src.is_file(): return _res(False, f"Not a file: {src.name}")
            shutil.copy2(src, d / src.name); got.append(src.name)
        return _res(True, f"{len(got)} files staged", dir=str(d), files=got)

    def check_files(self, files, rules):
        problems = []; names = [Path(f).name for f in files]
        if rules.get("max_files") and len(files) > rules["max_files"]: problems.append(f"Too many files ({len(files)} > {rules['max_files']}).")
        for req in rules.get("required", []):
            if req.lower() not in [n.lower() for n in names]: problems.append(f"Missing required file: {req}")
        for f in files:
            p = Path(f); n = p.name
            if not p.is_file(): problems.append(f"{n}: not found"); continue
            if rules.get("ext") and p.suffix.lower().lstrip(".") not in rules["ext"]: problems.append(f"{n}: extension must be one of {', '.join(rules['ext'])}")
            if rules.get("max_mb") and p.stat().st_size > rules["max_mb"] * 1048576: problems.append(f"{n}: bigger than {rules['max_mb']:g} MB")
            if rules.get("name_regex") and not re.fullmatch(rules["name_regex"], p.stem): problems.append(f"{n}: name does not match the required pattern")
            if p.stat().st_size == 0: problems.append(f"{n}: file is empty")
        return problems

    def _dl_files(self, a):
        if a.get("files"): return [str(f) for f in a["files"]]
        d = self._proj_dir(str(a.get("name", ""))) / "to_submit"
        return sorted(str(x) for x in d.iterdir() if x.is_file()) if d.is_dir() else []

    def _dl_check(self, a):
        files = self._dl_files(a); rules = self.store.d["rules"].get(str(a.get("rules", "default")), {})
        if not files: return _res(False, "No files to check.")
        probs = self.check_files(files, rules)
        return _res(not probs, "all rules passed" if not probs else f"{len(probs)} problems", problems=probs, files=[Path(f).name for f in files], rules=rules)

    def _dl_upload(self, a):
        """Gated: always asks on the PC with the file list and the destination. HTTPS only. Re-checks the rules first."""
        url = str(a.get("url", "")); u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or not u.hostname: return _res(False, "Upload URL must be https.")
        files = self._dl_files(a); rules = self.store.d["rules"].get(str(a.get("rules", "default")), {})
        if not files: return _res(False, "No files to upload.")
        probs = self.check_files(files, rules)
        if probs: return _res(False, "Rules failed, nothing uploaded.", problems=probs)
        if len(files) > 5: return _res(False, "Max 5 files per upload.")
        self.audit(f"DELIVERY UPLOAD to {u.hostname}: {[Path(f).name for f in files]}")
        body, ctype = self._multipart(files, a.get("field", "file"))
        req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": ctype, "User-Agent": "Assistant.AI"})
        with (getattr(self, 'upload_opener', None) or urllib.request.urlopen)(req, timeout=60) as r: code = r.status
        self.store.d["uploads"].append({"t": time.time(), "host": u.hostname, "files": [Path(f).name for f in files], "status": code}); self.store.save()
        return _res(200 <= code < 300, f"HTTP {code}", status=code)

    @staticmethod
    def _multipart(files, field):
        b = "----aai" + uuid.uuid4().hex; out = b""
        for f in files:
            p = Path(f); ct = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            out += (f'--{b}\r\nContent-Disposition: form-data; name="{field}"; filename="{p.name}"\r\nContent-Type: {ct}\r\n\r\n').encode("utf-8") + p.read_bytes() + b"\r\n"
        return out + f"--{b}--\r\n".encode(), "multipart/form-data; boundary=" + b

    # ---------------- Files / Sites / Screen / Power / Tasks ----------------
    def _fl_list(self, a):
        p = Path(str(a.get("path", "."))).expanduser()
        if not p.is_dir(): return _res(False, "Not a folder.")
        items = [{"name": x.name, "dir": x.is_dir(), "size": x.stat().st_size if x.is_file() else 0} for x in sorted(p.iterdir())[:200]]
        return _res(True, f"{len(items)} items", items=items)

    def _fl_stat(self, a):
        p = Path(str(a.get("path", "")))
        if not p.exists(): return _res(False, "Not found.")
        s = p.stat(); return _res(True, "", size=s.st_size, mtime=self._fmt(s.st_mtime), dir=p.is_dir())

    def _sx_list(self, a): return _res(True, "", sites=self.sites.list())

    def _sx_check(self, a):
        r = self.sites.check(str(a.get("id", ""))); return _res(r is not None, "checked" if r is not None else "No such site or busy", result=str(r)[:500])

    def _drv(self): return inputdrv.driver()

    def _sc_size(self, a):
        r = self._drv().rect(); return _res(True, "", rect=list(r))

    def _sc_xy(self, a):
        l, t, w, h = self._drv().rect()
        if "nx" in a: return int(l + min(max(float(a["nx"]), 0), 1) * (w - 1)), int(t + min(max(float(a["ny"]), 0), 1) * (h - 1))
        x, y = int(a["x"]), int(a["y"]); return min(max(x, l), l + w - 1), min(max(y, t), t + h - 1)

    def _sc_click(self, a):
        x, y = self._sc_xy(a); self._drv().move(x, y); self._drv().click(a.get("b", "left"), int(a.get("n", 1))); return _res(True, f"clicked {x},{y}")

    def _sc_type(self, a):
        s = str(a.get("text", ""))[:400]; self._drv().text(s); return _res(True, f"typed {len(s)} chars")

    def _sc_key(self, a): self._drv().key(str(a.get("keys", ""))); return _res(True, "ok")

    def _pw_lock(self, a): self._drv().power("lock"); return _res(True, "locked")
    def _pw_restart(self, a): self._drv().power("restart"); self.ui_event("power", {"op": "restart", "at": time.time() + 30}); return _res(True, "restart in 30 s (cancel on the PC)")
    def _pw_shutdown(self, a): self._drv().power("shutdown"); self.ui_event("power", {"op": "shutdown", "at": time.time() + 30}); return _res(True, "shutdown in 30 s (cancel on the PC)")

    def _tk_list(self, a): return _res(True, "", tasks=[{k: x.get(k) for k in ("id", "name", "kind", "enabled", "last_status")} for x in self.tasks])
