"""Assistant.AI PC agent core (no GUI). Pairs with a controller, runs approved PowerShell commands, logs everything."""
import os, sys, json, time, socket, getpass, platform, threading, subprocess, base64, uuid, signal, hashlib, datetime
from pathlib import Path
import relay as R
import sitewatch, livecore, inputdrv, agents

VERSION = "3.6.0"
HEARTBEAT_SEC = 15
POLL_SEC = 2
PAIR_TTL = 600
MAX_OUT = 150000
IS_WIN = os.name == "nt"
MAX_FILE = 15 * 1024 * 1024      # getfile size limit
CHUNK = 150 * 1024               # raw bytes per file message
SCHED_SEC = 15                   # scheduler check period
MAX_TASKS = 50
LOW_BATT = 20


def state_dir() -> Path:
    base = os.environ.get("ASSISTANT_AI_HOME") or os.path.join(os.environ.get("APPDATA", str(Path.home())), "AssistantAI")
    p = Path(base); p.mkdir(parents=True, exist_ok=True)
    return p


PS_PREFIX = "[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ProgressPreference='SilentlyContinue';"
def _ps_exe():
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or ""
    full = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe") if root else ""
    return full if full and os.path.exists(full) else "powershell.exe"


PS_EXE = _ps_exe()          # full path, so a odd PATH entry cannot be picked
_PS_COMMON = [PS_EXE, "-NoProfile", "-NonInteractive"]


def _flavors():
    """Different ways to start the child process. Windows can refuse (WinError 5) depending on how the parent was started
    (windowed exe, hidden wrapper, job object, handle inheritance), so we try several."""
    NOWIN, DETACHED, NEWCON = 0x08000000, 0x00000008, 0x00000010
    def hidden():
        si = subprocess.STARTUPINFO(); si.dwFlags |= 1; si.wShowWindow = 0      # STARTF_USESHOWWINDOW, SW_HIDE
        return si
    mk = lambda flags, si: (lambda: dict(creationflags=flags, **({"startupinfo": hidden()} if si and hasattr(subprocess, "STARTUPINFO") else {})))
    return [("nowin", mk(NOWIN, False)), ("hidden", mk(0, True)), ("newcon", mk(NEWCON, True)),
            ("detached", mk(DETACHED, True)), ("nowin-noclose", lambda: dict(creationflags=NOWIN, close_fds=False))]


def shell_variants(cmd: str, tmpdir):
    """Ways to start PowerShell, best first. Returns (list of (name, argv), script_path_or_None).
    No -EncodedCommand (some Windows setups block it). Chain: -File + Bypass, -File, -Command + Bypass, -Command."""
    if os.environ.get("ASSISTANT_AI_SHELL") == "sh" or not IS_WIN:
        return [("sh", ["sh", "-c", cmd])], None
    path = None
    try:
        path = os.path.join(str(tmpdir), "run-" + uuid.uuid4().hex[:12] + ".ps1")
        with open(path, "w", encoding="utf-8-sig", newline="\r\n") as f:   # BOM so PowerShell 5.1 reads UTF-8 correctly
            f.write(PS_PREFIX + "\n" + cmd + "\n")
    except Exception:
        path = None
    v = []
    if path:
        v.append(("file+bypass", _PS_COMMON + ["-ExecutionPolicy", "Bypass", "-File", path]))
        v.append(("file", _PS_COMMON + ["-File", path]))
    v.append(("command+bypass", _PS_COMMON + ["-ExecutionPolicy", "Bypass", "-Command", PS_PREFIX + cmd]))
    v.append(("command", _PS_COMMON + ["-Command", PS_PREFIX + cmd]))
    if path:                                   # last resorts: go through cmd.exe
        v.append(("cmd+file", ["cmd.exe", "/d", "/c"] + _PS_COMMON + ["-ExecutionPolicy", "Bypass", "-File", path]))
        v.append(("cmd+file2", ["cmd.exe", "/d", "/c"] + _PS_COMMON + ["-File", path]))
    return v, path


def _policy_blocked(stderr: str) -> bool:
    e = stderr.lower()
    # only messages that mean the script file never ran (so retrying cannot run the command twice)
    return "running scripts is disabled" in e or "cannot be loaded because running scripts" in e


def kill_tree(p):
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
    except Exception:
        try: p.kill()
        except Exception: pass


class AgentCore(livecore.LiveMixin, agents.AgentsMixin):
    def __init__(self, log, ui_event, approve_cmd, approve_pair):
        """log(str); ui_event(kind, data); approve_cmd(cmd)->bool; approve_pair(name, sas)->bool (both may block)."""
        self.log, self.ui_event, self.approve_cmd, self.approve_pair = log, ui_event, approve_cmd, approve_pair
        self.dir = state_dir()
        self.state_file = self.dir / "state.json"
        self.audit_file = self.dir / "audit.log"
        self.st = self._load()
        self.pending = None           # {"sk","pk","code","expires"}
        self.relay = None
        self._quit = threading.Event()
        self._stop_flag = threading.Event()
        self._procs = set()
        self._lock = threading.Lock()
        self._pair_last = 0
        self._sess_last = {}          # sid -> last relay row id seen
        self._uploads = {}
        self._hb_at = {}              # sid -> last heartbeat time
        self._last_err = ""
        self._last_purge = 0
        self._thread = None
        self.tasks_file = self.dir / "tasks.json"
        self.tasks = self._load_tasks()
        self._tlock = threading.RLock()
        self._running_tasks = set()
        self._batt_low = False
        self.sites = sitewatch.SiteWatcher(str(self.dir), self.event, self.audit, self.log)
        self._live_init()
        self._configure_relay()

    # ---- state ----
    def _load(self):
        try:
            d = json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        d.setdefault("url", ""); d.setdefault("key", "")
        d.setdefault("email", "")
        d.setdefault("access_token", ""); d.setdefault("refresh_token", "")
        d.setdefault("token_exp", 0); d.setdefault("uid", "")
        d.setdefault("device_name", socket.gethostname())
        d.setdefault("require_approval", False)
        d.setdefault("paused", False)
        d.setdefault("controllers", [])
        old = d.pop("paired", None)          # v1/v2 single-controller state
        if old and not any(c.get("sid") == old.get("sid") for c in d["controllers"]):
            old.setdefault("ask", False); old.setdefault("kind", "cli"); d["controllers"].append(old)
        return d

    def save(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.st, indent=1), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def audit(self, line):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            with open(self.audit_file, "a", encoding="utf-8") as f:
                f.write(f"[{stamp}] {line}\n")
        except Exception:
            pass
        self.log(f"[{stamp}] {line}")

    def _configure_relay(self):
        self.relay = R.Relay(self.st["url"], self.st["key"]) if self.st["url"] and self.st["key"] else None
        if self.relay:
            self.relay.access_token = self.st.get("access_token", "")
            self.relay.refresh_token = self.st.get("refresh_token", "")
            self.relay.token_exp = float(self.st.get("token_exp", 0) or 0)
            self.relay.uid = self.st.get("uid", "")
            self.relay.on_token = self._save_token

    def _save_token(self, access, refresh, exp, uid):
        self.st["access_token"], self.st["refresh_token"] = access, refresh
        self.st["token_exp"], self.st["uid"] = exp, uid
        self.save()

    def sign_in(self, email, password):
        if not self.relay:
            raise RuntimeError("Set the relay URL and key first")
        self.relay.sign_in(email, password)   # persists via on_token
        self.st["email"] = email.strip(); self.save()
        self.audit(f"Signed in to the relay as {self.st['email']}")
        self.ui_event("status", self.status_text())
        return self.st["email"]

    def sign_out(self):
        if self.relay:
            self.relay.sign_out()
        self.st["email"] = ""; self.save()
        self.audit("Signed out of the relay")
        self.ui_event("status", self.status_text())

    def set_relay(self, url, key):
        self.st["url"], self.st["key"] = url.strip(), key.strip()
        self.save(); self._configure_relay()

    def configured(self):
        return self.relay is not None

    # ---- lifecycle ----
    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        threading.Thread(target=self._sched_loop, daemon=True).start()
        self.sites.start()
        self.agents_start()
        self.ui_event("status", self.status_text())

    def quit(self):
        self.event("agent_stopping")
        self.live_end_all("PC app closing"); self._quit.set(); self.sites.stop(); self._kill_all()

    def status_text(self):
        if not self.configured():
            return "Relay not set up"
        if self.st["paused"]:
            return "PAUSED (remote control off)"
        cs = self.st["controllers"]
        if len(cs) == 1:
            return "Paired with: " + cs[0].get("ctl_name", "controller")
        if cs:
            return f"Paired: {len(cs)} controllers"
        if self.pending:
            return "Waiting for controller to pair"
        return "Not paired"

    # ---- pairing ----
    def start_pairing(self):
        if not self.configured():
            raise RuntimeError("Set the relay URL and key first")
        sk, pk = R.gen_keypair()
        code = R.new_code()
        self.pending = {"sk": sk, "pk": pk, "code": code, "expires": time.time() + PAIR_TTL}
        self._pair_last = 0
        s = R.make_pairing_string(self.st["url"], self.st["key"], code, pk, self.st["device_name"])
        self.audit("Pairing code created (valid 10 minutes)")
        self.ui_event("status", self.status_text())
        return code, s

    def cancel_pairing(self):
        self.pending = None
        self.ui_event("status", self.status_text())

    def controllers(self):
        return list(self.st["controllers"])

    def get_controller(self, sid):
        for c in self.st["controllers"]:
            if c["sid"] == sid: return c
        return None

    def revoke(self, sid):
        """Remove one controller's access."""
        c = self.get_controller(sid)
        if not c: return False
        self._live_end(sid, "controller revoked on the PC")
        self.event("unpaired", controller=c.get("ctl_name"))
        self.st["controllers"].remove(c); self.save()
        self._sess_last.pop(sid, None)
        self.audit(f"Controller REVOKED: '{c.get('ctl_name')}' (fingerprint {c.get('fp')})")
        self.ui_event("status", self.status_text())
        return True

    def unpair(self):
        """Remove ALL controllers."""
        for c in self.controllers():
            self.revoke(c["sid"])
        self._kill_all()
        self.audit("All controllers unpaired")

    def set_controller_ask(self, sid, v):
        c = self.get_controller(sid)
        if c:
            c["ask"] = bool(v); self.save()
            self.audit(f"Controller '{c.get('ctl_name')}': ask before each command = {'ON' if v else 'OFF'}")
            self.ui_event("status", self.status_text())

    def needs_ask(self, p):
        return bool(self.st["require_approval"] or p.get("ask"))

    # ---- controls ----
    def set_paused(self, v: bool):
        self.st["paused"] = bool(v); self.save()
        if v: self.live_end_all("remote control paused")
        self.audit("Remote control " + ("PAUSED" if v else "RESUMED"))
        self.event("paused" if v else "resumed")
        self.ui_event("status", self.status_text())

    def set_require_approval(self, v: bool):
        self.st["require_approval"] = bool(v); self.save()

    def emergency_stop(self):
        """Kill running commands and pause remote control until the user resumes."""
        self._stop_flag.set()
        self.live_end_all("EMERGENCY STOP on the PC")
        self._kill_all()
        self.st["paused"] = True; self.save()
        self.audit("EMERGENCY STOP pressed: running commands killed, remote control paused")
        self.event("emergency_stop")
        self.ui_event("status", self.status_text())
        threading.Timer(2.0, self._stop_flag.clear).start()

    def _kill_all(self):
        with self._lock:
            for p in list(self._procs):
                kill_tree(p)

    # ---- main loop ----
    def _loop(self):
        while not self._quit.is_set():
            try:
                self._tick()
                self._last_err = ""
            except Exception as e:
                if str(e) != self._last_err:
                    self._last_err = str(e)
                    self.log(f"[relay] {e}")
            self._quit.wait(0.3 if self._live else POLL_SEC)

    def _tick(self):
        if not self.relay:
            return
        now = time.time()
        if now - self._last_purge > 3600:
            self._last_purge = now
            try: self.relay.purge()
            except Exception: pass
        for p in self.controllers():
            sid = p["sid"]
            try:
                if not self._hb_at.get(sid + "start"):
                    self._hb_at[sid + "start"] = 1
                    self.event("agent_started", version=VERSION, paused=self.st["paused"])
                if now - self._hb_at.get(sid, 0) >= HEARTBEAT_SEC:
                    self._hb_at[sid] = now
                    self._send(p, {"type": "heartbeat", "paused": self.st["paused"]}, "h")
                for row in self.relay.fetch(sid, self._sess_last.get(sid, 0), not_sender="p"):
                    self._sess_last[sid] = max(self._sess_last.get(sid, 0), row["id"])
                    self._handle(p, row["payload"])
            except Exception as e:
                if str(e) != self._last_err:
                    self._last_err = str(e); self.log(f"[relay] {e}")
        if self.pending:
            if now > self.pending["expires"]:
                self.pending = None
                self.audit("Pairing code expired")
                self.ui_event("status", self.status_text())
                return
            ch = R.pair_channel(self.pending["code"])
            for row in self.relay.fetch(ch, self._pair_last, not_sender="p"):
                self._pair_last = max(self._pair_last, row["id"])
                if self._handle_pair_req(ch, row["payload"]):
                    break

    def _send(self, p, obj, chan=""):
        obj = dict(obj); obj["seq"] = int(time.time() * 1000); obj["ts"] = time.time()
        self.relay.send(p["sid"] + chan, "p", R.seal(p["k_p2c"], obj, p["sid"] + "p"))

    def event(self, evname, /, **data):
        """Post an event for the paired controller (channel 'e'). Never raises."""
        if not self.relay:
            return
        for p in self.controllers():
            try:
                self._send(p, {"type": "event", "event": evname, "host": self.st["device_name"], "data": data}, "e")
            except Exception as e:
                self.log(f"[relay] could not post event {evname}: {e}")

    # ---- pairing request ----
    def _handle_pair_req(self, ch, payload) -> bool:
        pend = self.pending
        try:
            req = json.loads(payload)
            ctl_pk = R.b64d(req["pk"])
            if len(ctl_pk) != 32 or req.get("t") != "pair_req":
                return False
            import hmac
            if not hmac.compare_digest(R.b64d(req["mac"]), R.pair_mac(pend["code"], ctl_pk)):
                return False
        except Exception:
            return False
        name = str(req.get("name", "controller"))[:60]
        code_sas = R.sas(pend["pk"], ctl_pk)
        self.audit(f"Pairing request from '{name}'. Verification number: {code_sas}")
        self.pending = None      # single use
        ok, ask = False, True
        try:
            r = self.approve_pair(name, code_sas)
            ok, ask = (bool(r[0]), bool(r[1])) if isinstance(r, tuple) else (bool(r), True)
        except Exception:
            ok = False
        if not ok:
            self.relay.send(ch, "p", json.dumps({"t": "pair_denied"}))
            self.audit("Pairing DENIED by user")
            self.ui_event("status", self.status_text())
            return True
        sess = R.derive_session(R.dh(pend["sk"], ctl_pk), pend["code"])
        sess.update({"ctl_pk": R.b64e(ctl_pk), "ctl_name": name, "last_seq": 0, "since": time.strftime("%Y-%m-%d %H:%M"),
                     "fp": R.fingerprint(ctl_pk), "ask": ask,
                     "kind": "phone" if name.lower().startswith("phone") else "cli"})
        self.st["controllers"] = [c for c in self.st["controllers"] if c.get("ctl_pk") != sess["ctl_pk"]] + [sess]
        self.save()
        self._sess_last[sess["sid"]] = 0
        blob = R.seal(sess["k_p2c"], {"type": "paired", "device": self.st["device_name"], "ts": time.time()}, sess["sid"] + "p")
        self.relay.send(ch, "p", json.dumps({"t": "pair_ok", "enc": blob}))
        self.audit(f"Pairing ALLOWED: controller '{name}' (fingerprint {sess['fp']}, ask before each command: {'ON' if ask else 'OFF'})")
        self._hb_at[sess["sid"] + "start"] = 1
        self.event("paired", controller=name)
        self.ui_event("status", self.status_text())
        return True

    # ---- session messages ----
    def _handle(self, p, payload):
        try:
            m = R.unseal(p["k_c2p"], payload, p["sid"] + "c")
        except Exception:
            self.log("[security] dropped a message that failed authentication")
            return
        seq, ts = int(m.get("seq", 0)), float(m.get("ts", 0))
        if seq <= p.get("last_seq", 0):
            return                                  # replay
        p["last_seq"] = seq; self.save()
        if abs(time.time() - ts) > R.MAX_SKEW:
            self.log("[security] dropped an old or future-dated message")
            return
        t = m.get("type")
        if t == "ping":
            self._send(p, {"type": "pong", "id": m.get("id")})
        elif t == "info":
            self._send(p, {"type": "info", "id": m.get("id"), "info": self.info()})
        elif t == "stop":
            self.emergency_stop()
            self._send(p, {"type": "stopped", "id": m.get("id")})
        elif t == "run":
            threading.Thread(target=self._run_cmd, args=(p, m), daemon=True).start()
        elif t == "getfile":
            threading.Thread(target=self._send_file, args=(p, m), daemon=True).start()
        elif t == "put_meta":
            threading.Thread(target=self._put_begin, args=(p, m), daemon=True).start()
        elif t == "put_chunk":
            self._put_chunk(p, m)                       # inline: chunks must be written in order
        elif t == "listdir":
            threading.Thread(target=self._list_dir, args=(p, m), daemon=True).start()
        elif t == "screenshot":
            threading.Thread(target=self._send_screenshot, args=(p, m), daemon=True).start()
        elif t == "live_start":
            threading.Thread(target=self._live_msg, args=(p, m), daemon=True).start()
        elif t in ("live_stop", "live_ping", "live_stat", "live_cfg"):
            self._live_msg(p, m)
        elif t == "input":
            self._input_msg(p, m)                       # inline: batches must run in order
        elif t == "agent":
            threading.Thread(target=self._agent_msg, args=(p, m), daemon=True).start()
        elif t == "power":
            threading.Thread(target=self._power_msg, args=(p, m), daemon=True).start()
        elif t in ("site_add", "site_list", "site_remove", "site_check", "site_enable", "site_disable"):
            threading.Thread(target=self._site_request, args=(p, m), daemon=True).start()
        elif t in ("task_add", "task_list", "task_remove", "task_enable", "task_disable", "task_run"):
            threading.Thread(target=self._task_request, args=(p, m), daemon=True).start()

    def info(self):
        return {"agent": "Assistant.AI " + VERSION, "hostname": socket.gethostname(), "user": getpass.getuser(),
                "os": platform.platform(), "cwd": os.getcwd(), "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "paused": self.st["paused"], "require_approval": self.st["require_approval"],
                "home": str(Path.home()), "mac": self._mac(), "live": self._live_caps()}

    @staticmethod
    def _mac():
        n = uuid.getnode()
        return None if (n >> 40) & 1 else ":".join(f"{(n >> i) & 0xff:02x}" for i in range(40, -1, -8))

    def _live_caps(self):
        try:
            d = inputdrv.driver(); return {"driver": d.name, "screen": list(d.rect())}
        except Exception as e:
            return {"driver": None, "error": str(e)[:80]}

    @staticmethod
    def _rm(path):
        if path:
            try: os.remove(path)
            except Exception: pass

    def _execute(self, cmd, timeout, cwd=None, _skip=()):
        """Run one PowerShell command. Returns dict(stdout, stderr, exit, status, duration)."""
        if cwd and not os.path.isdir(cwd):
            return dict(stdout="", stderr=f"cwd not found: {cwd}", exit=-4, status="error", duration=0)
        t0 = time.time(); status = "done"
        tmpdir = self.dir / "run"
        try: tmpdir.mkdir(parents=True, exist_ok=True)
        except Exception: pass
        variants, script = shell_variants(cmd, tmpdir)
        if IS_WIN and os.environ.get("ASSISTANT_AI_SHELL") != "sh":
            modes = [(f"{fn}/{vn}", argv, fk) for fn, fk in _flavors() for vn, argv in variants]
        else:
            modes = [("sh", variants[0][1], lambda: dict(start_new_session=True))]
        modes = [m for m in modes if m[0] not in _skip] or modes
        pref = getattr(self, "_ps_mode", None)
        if pref:
            modes = [m for m in modes if m[0] == pref] + [m for m in modes if m[0] != pref]
        proc = None; errs = []; used = None
        for name, argv, fk in modes:
            try:
                proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, **fk())
                used = name; break
            except Exception as e:                 # e.g. WinError 5 (access denied): try the next way
                errs.append(f"{name}: {e}")
        if errs and not getattr(self, "_shell_err_logged", False):
            self._shell_err_logged = True
            self.log("[shell] these ways failed to start: " + " | ".join(errs[:6]) + (" ..." if len(errs) > 6 else ""))
        if proc is None:
            self._rm(script)
            return dict(stdout="", stderr="could not start PowerShell: " + " | ".join(errs[-3:]), exit=-1, status="error", duration=0)
        if used != "sh" and used != getattr(self, "_ps_mode", None):
            self._ps_mode = used; self.log(f"[shell] using mode: {used}")
        with self._lock: self._procs.add(proc)
        out = err = b""
        try:
            while True:
                try:
                    out, err = proc.communicate(timeout=0.5); break
                except subprocess.TimeoutExpired:
                    if self._stop_flag.is_set():
                        status = "stopped"; kill_tree(proc); out, err = proc.communicate(); break
                    if time.time() - t0 > timeout:
                        status = "timeout"; kill_tree(proc); out, err = proc.communicate(); break
        finally:
            with self._lock: self._procs.discard(proc)
            self._rm(script)
        if status == "done" and self._stop_flag.is_set():
            status = "stopped"
        so = out.decode("utf-8", "replace"); se = err.decode("utf-8", "replace")
        if len(so) > MAX_OUT: so = so[:MAX_OUT] + "\n...(truncated)"
        if len(se) > MAX_OUT: se = se[:MAX_OUT] + "\n...(truncated)"
        if (status == "done" and proc.returncode != 0 and not so and used and "/file" in used
                and _policy_blocked(se) and len(_skip) < 3):
            self.log(f"[shell] '{used}' blocked by script policy; retrying another way")
            return self._execute(cmd, timeout, cwd, tuple(_skip) + (used,))
        return dict(stdout=so, stderr=se, exit=proc.returncode, status=status, duration=round(time.time() - t0, 2))

    def _run_cmd(self, p, m):
        cid = m.get("id")
        cmd = str(m.get("cmd", ""))
        timeout = max(1, min(int(m.get("timeout", 120)), 1800))
        cwd = m.get("cwd") or None
        def reply(**kw):
            try: self._send(p, dict(type="result", id=cid, **kw))
            except Exception as e: self.log(f"[relay] could not send result: {e}")
        if self.st["paused"]:
            self.audit("Command refused (remote control is paused): " + cmd[:200])
            return reply(stdout="", stderr="Remote control is paused on the PC.", exit=-3, status="paused")
        self.audit(f"COMMAND RECEIVED ({p.get('ctl_name')}): " + cmd)
        if self.needs_ask(p):
            ok = False
            try: ok = bool(self.approve_cmd(f"[من: {p.get('ctl_name')}]\n" + cmd))
            except Exception: pass
            if not ok:
                self.audit("Command DENIED by user")
                return reply(stdout="", stderr="Denied by the PC user.", exit=-2, status="denied")
        r = self._execute(cmd, timeout, cwd)
        self.audit(f"COMMAND FINISHED: status={r['status']} exit={r['exit']} time={r['duration']}s stdout={len(r['stdout'])}B stderr={len(r['stderr'])}B")
        reply(**r)
        self.event("command_finished", cmd=cmd[:120], status=r["status"], exit=r["exit"], seconds=r["duration"], by=p.get("ctl_name"))

    # ---------- feature: fetch file ----------
    def _send_file(self, p, m):
        cid = m.get("id"); path = os.path.expandvars(os.path.expanduser(str(m.get("path", ""))))
        def err(msg):
            try: self._send(p, {"type": "file_error", "id": cid, "error": msg})
            except Exception as e: self.log(f"[relay] could not send file error: {e}")
        if self.st["paused"]:
            self.audit("File request refused (remote control is paused): " + path)
            return err("Remote control is paused on the PC.")
        self.audit(f"FILE REQUESTED ({p.get('ctl_name')}): " + path)
        if not os.path.isfile(path):
            self.audit("File request failed: not a file / not found")
            return err("File not found (or it is a folder).")
        try:
            size = os.path.getsize(path)
        except Exception as e:
            return err(str(e))
        if size > MAX_FILE:
            self.audit(f"File request refused: {size} bytes is over the {MAX_FILE // 1048576} MB limit")
            return err(f"File is {size} bytes; the limit is {MAX_FILE} bytes (15 MB).")
        if self.needs_ask(p):
            ok = False
            try: ok = bool(self.approve_cmd("[إرسال ملف للمتحكم / send file]\n" + path + f"\n({size} bytes)"))
            except Exception: pass
            if not ok:
                self.audit("File request DENIED by user")
                return err("Denied by the PC user.")
        try:
            data = open(path, "rb").read()
        except Exception as e:
            self.audit(f"File read failed: {e}")
            return err(f"Could not read the file: {e}")
        self._send_blob(p, cid, os.path.basename(path), data, err)

    def _send_blob(self, p, cid, name, data, err):
        """Send bytes to one controller as file_meta + file_chunk messages (same wire format for files and screenshots)."""
        path = name
        sha = hashlib.sha256(data).hexdigest()
        n = max(1, -(-len(data) // CHUNK))
        try:
            self._send(p, {"type": "file_meta", "id": cid, "name": name, "size": len(data), "sha256": sha, "chunks": n})
            for i in range(n):
                if self._stop_flag.is_set() or self.st["paused"]:
                    self.audit("File transfer aborted (STOP/pause)")
                    return err("Transfer aborted on the PC.")
                self._send(p, {"type": "file_chunk", "id": cid, "i": i, "d": base64.b64encode(data[i * CHUNK:(i + 1) * CHUNK]).decode()}, "f")
        except Exception as e:
            self.audit(f"File transfer failed: {e}")
            return
        self.audit(f"FILE SENT: {name} {len(data)} bytes sha256={sha[:12]}...")
        self.event("file_sent", name=name, size=len(data))

    # ---------- feature: receive a file from a controller (phone -> PC) ----------
    UPLOAD_RISKY = {".exe", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".msi", ".lnk", ".scr",
                    ".com", ".hta", ".reg", ".dll", ".jar", ".py", ".pyw", ".msc", ".cpl"}

    @staticmethod
    def safe_name(name):
        name = os.path.basename(str(name).replace("\\", "/"))
        name = "".join(ch for ch in name if ch >= " " and ch not in '<>:"/\\|?*').strip(" .")[:150]
        if not name: name = "file"
        if name.split(".")[0].upper() in ("CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "LPT1", "LPT2", "LPT3"): name = "_" + name
        return name

    def upload_dir(self):
        d = Path(os.environ.get("ASSISTANT_AI_UPLOAD_DIR") or (Path.home() / "Downloads" / "Phone"))
        d.mkdir(parents=True, exist_ok=True); return d

    def _put_begin(self, p, m):
        cid = m.get("id")
        def reply(**kw):
            try: self._send(p, dict(id=cid, **kw))
            except Exception as e: self.log(f"[relay] could not send upload reply: {e}")
        def fail(msg): return reply(type="put_error", error=msg)
        try:
            size = int(m.get("size", -1)); n = int(m.get("chunks", -1)); sha = str(m.get("sha256", "")); cs = int(m.get("cs", CHUNK))
        except Exception:
            return fail("Bad upload request.")
        if self.st["paused"]:
            self.audit("Upload refused (remote control is paused)"); return fail("Remote control is paused on the PC.")
        if not (0 <= size <= MAX_FILE) or not (1024 <= cs <= 262144) or n != max(1, -(-size // cs)) or len(sha) != 64:
            return fail(f"Upload refused: size must be 0 to {MAX_FILE // 1048576} MB and the request must be well formed.")
        name = self.safe_name(m.get("name", "file")); ext = os.path.splitext(name)[1].lower()
        risky = ext in self.UPLOAD_RISKY
        self.audit(f"UPLOAD REQUESTED ({p.get('ctl_name')}): {name} {size} bytes" + (" [executable type: asking]" if risky else ""))
        if self.needs_ask(p) or risky:                       # programs/scripts always need an on-screen OK, even with ask off
            ok = False
            try: ok = bool(self.approve_cmd(f"[من: {p.get('ctl_name')}]\n[استقبال ملف / receive file]\n{name} ({size} bytes)\n" + ("تحذير: ملف قابل للتشغيل (برنامج أو سكريبت)\n" if risky else "") + "هيتحفظ في: Downloads\\Phone"))
            except Exception: pass
            if not ok:
                self.audit("Upload DENIED by user"); return fail("Denied by the PC user.")
        try:
            d = self.upload_dir(); final = d / name; k = 1
            while final.exists():
                final = d / f"{os.path.splitext(name)[0]} ({k}){os.path.splitext(name)[1]}"; k += 1
            part = str(final) + ".part"; open(part, "wb").close()
        except Exception as e:
            return fail(f"Could not create the file on the PC: {e}")
        now = time.time()
        for key in [k2 for k2, v in self._uploads.items() if now - v["t"] > 900]:
            self._rm(self._uploads.pop(key)["part"])
        self._uploads[(p["sid"], cid)] = dict(final=str(final), part=part, size=size, sha=sha, n=n, cs=cs, got=set(), t=now)
        reply(type="put_ready")

    def _put_chunk(self, p, m):
        cid = m.get("id"); st = self._uploads.get((p["sid"], cid))
        def reply(**kw):
            try: self._send(p, dict(id=cid, **kw))
            except Exception as e: self.log(f"[relay] could not send upload reply: {e}")
        if not st: return reply(type="put_error", error="Unknown or expired upload.")
        if self.st["paused"] or self._stop_flag.is_set():
            self._rm(self._uploads.pop((p["sid"], cid))["part"]); return reply(type="put_error", error="Upload aborted on the PC.")
        try:
            i = int(m.get("i")); data = base64.b64decode(m.get("d", ""))
            if not (0 <= i < st["n"]) or len(data) > st["cs"]: raise ValueError("bad chunk")
            with open(st["part"], "r+b") as f:
                f.seek(i * st["cs"]); f.write(data)
            st["got"].add(i); st["t"] = time.time()
        except Exception as e:
            self._rm(self._uploads.pop((p["sid"], cid))["part"]); self.audit(f"Upload failed: {e}")
            return reply(type="put_error", error="Bad chunk.")
        if len(st["got"]) < st["n"]: return
        self._uploads.pop((p["sid"], cid), None)
        h = hashlib.sha256()
        with open(st["part"], "rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""): h.update(blk)
        if os.path.getsize(st["part"]) != st["size"] or h.hexdigest() != st["sha"]:
            self._rm(st["part"]); self.audit("Upload FAILED checksum"); return reply(type="put_error", error="Checksum mismatch. File not saved.")
        os.replace(st["part"], st["final"])
        self.audit(f"UPLOAD SAVED: {st['final']} {st['size']} bytes sha256={st['sha'][:12]}...")
        self.event("file_received", name=os.path.basename(st["final"]), size=st["size"])
        reply(type="put_done", path=st["final"], size=st["size"])

    # ---------- feature: browse folders ----------
    MAX_ENTRIES = 400

    def _list_dir(self, p, m):
        cid = m.get("id")
        def reply(**kw):
            try: self._send(p, dict(type="dirlist", id=cid, **kw))
            except Exception as e: self.log(f"[relay] could not send folder list: {e}")
        raw = str(m.get("path", "") or "")
        path = os.path.normpath(os.path.expandvars(os.path.expanduser(raw))) if raw else ""
        if self.st["paused"]:
            self.audit("Folder list refused (remote control is paused)")
            return reply(error="Remote control is paused on the PC.")
        self.audit(f"FOLDER LISTED ({p.get('ctl_name')}): " + (path or "(roots)"))
        if self.needs_ask(p):
            ok = False
            try: ok = bool(self.approve_cmd(f"[من: {p.get('ctl_name')}]\n[عرض محتوى مجلد / list folder]\n" + (path or "(drives)")))
            except Exception: pass
            if not ok:
                self.audit("Folder list DENIED by user")
                return reply(error="Denied by the PC user.")
        entries = []
        try:
            if not path:                                    # top level: drives + common folders
                home = str(Path.home())
                if IS_WIN:
                    for L in "CDEFGHIJKLMNOPQRSTUVWXYZAB":
                        if os.path.exists(L + ":\\"): entries.append(dict(name=L + ":", dir=True, size=0, p=L + ":\\"))
                else:
                    entries.append(dict(name="/", dir=True, size=0, p="/"))
                for nm in ("Desktop", "Downloads", "Documents", "Pictures"):
                    q = os.path.join(home, nm)
                    if os.path.isdir(q): entries.append(dict(name="~/" + nm, dir=True, size=0, p=q))
                entries.append(dict(name="~ (home)", dir=True, size=0, p=home))
                return reply(path="", parent=None, entries=entries, truncated=False, total=len(entries))
            if not os.path.isdir(path):
                return reply(error="Folder not found.")
            items = []
            with os.scandir(path) as it:
                for e in it:
                    try:
                        isd = e.is_dir(follow_symlinks=False) or e.is_dir()
                        st = e.stat()
                        items.append(dict(name=e.name, dir=bool(isd), size=0 if isd else st.st_size, mtime=int(st.st_mtime), p=e.path))
                    except Exception:
                        items.append(dict(name=e.name, dir=False, size=0, p=e.path))
            items.sort(key=lambda x: (not x["dir"], x["name"].lower()))
            total = len(items)
            par = os.path.dirname(path)
            reply(path=path, parent=("" if par == path else par), entries=items[:self.MAX_ENTRIES], truncated=total > self.MAX_ENTRIES, total=total)
        except PermissionError:
            reply(error="Access denied by Windows for this folder.")
        except Exception as e:
            reply(error=str(e))

    # ---------- feature: screenshot on demand ----------
    def _grab_screen(self):
        """Returns JPEG bytes of the whole screen (all monitors), max 1920 px wide."""
        data, _ = self._jpeg(self._grab_image(), 1920, 72)
        return data

    def _send_screenshot(self, p, m):
        cid = m.get("id")
        def err(msg):
            try: self._send(p, {"type": "file_error", "id": cid, "error": msg})
            except Exception as e: self.log(f"[relay] could not send file error: {e}")
        if self.st["paused"]:
            self.audit("Screenshot refused (remote control is paused)")
            return err("Remote control is paused on the PC.")
        self.audit(f"SCREENSHOT REQUESTED ({p.get('ctl_name')})")
        if self.needs_ask(p):
            ok = False
            try: ok = bool(self.approve_cmd(f"[من: {p.get('ctl_name')}]\n[لقطة شاشة / screenshot of your screen]"))
            except Exception: pass
            if not ok:
                self.audit("Screenshot DENIED by user")
                return err("Denied by the PC user.")
        try:
            im = self._grab_image(); data, size = self._jpeg(im, 1920, 72); self._last_shot[p["sid"]] = size
        except Exception as e:
            self.audit(f"Screenshot failed: {e}")
            return err(f"Could not capture the screen: {e}")
        self._send_blob(p, cid, time.strftime("screenshot-%Y%m%d-%H%M%S.jpg"), data, err)

    # ---------- feature: scheduled tasks ----------
    def _load_tasks(self):
        try:
            t = json.loads(self.tasks_file.read_text(encoding="utf-8"))
            return t if isinstance(t, list) else []
        except Exception:
            return []

    def _save_tasks(self):
        with self._tlock:
            tmp = self.tasks_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.tasks, indent=1, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.tasks_file)
        self.ui_event("tasks", None)

    @staticmethod
    def task_when(t):
        return f"daily at {t['time']}" if t["kind"] == "daily" else f"every {t['minutes']} min"

    def add_task(self, name, cmd, kind, when, source="local"):
        name = str(name).strip()[:60]; cmd = str(cmd).strip()
        if not name or not cmd: raise ValueError("اسم المهمة والأمر مطلوبين")
        if len(cmd) > 4000: raise ValueError("الأمر طويل جداً")
        if len(self.tasks) >= MAX_TASKS: raise ValueError("عدد المهام وصل الحد الأقصى")
        t = {"id": uuid.uuid4().hex[:8], "name": name, "cmd": cmd, "kind": kind, "enabled": True, "source": source,
             "created": time.time(), "last_run": time.time(), "last_status": "-", "last_exit": None, "last_output": ""}
        self._apply_when(t, kind, when)
        with self._tlock: self.tasks.append(t)
        self._save_tasks()
        self.audit(f"TASK ADDED ({source}): '{name}' {self.task_when(t)}: {cmd}")
        return t

    @staticmethod
    def _apply_when(t, kind, when):
        if kind == "daily":
            try: time.strptime(str(when), "%H:%M")
            except Exception: raise ValueError("الوقت لازم يبقى بالشكل HH:MM مثل 09:30")
            t["kind"] = "daily"; t["time"] = "%02d:%02d" % tuple(int(x) for x in str(when).split(":")); t.pop("minutes", None)
        elif kind == "interval":
            try: mins = int(when)
            except Exception: raise ValueError("عدد الدقايق لازم يبقى رقم")
            if not 1 <= mins <= 10080: raise ValueError("الدقايق من 1 لـ 10080")
            t["kind"] = "interval"; t["minutes"] = mins; t.pop("time", None)
        else:
            raise ValueError("نوع الجدولة غير معروف")

    def get_task(self, tid):
        with self._tlock:
            for t in self.tasks:
                if t["id"] == tid: return t
        return None

    def update_task(self, tid, name, cmd, kind, when):
        t = self.get_task(tid)
        if not t: raise ValueError("المهمة مش موجودة")
        new = dict(t); self._apply_when(new, kind, when)
        new["name"] = str(name).strip()[:60]; new["cmd"] = str(cmd).strip()
        if not new["name"] or not new["cmd"]: raise ValueError("اسم المهمة والأمر مطلوبين")
        new["last_run"] = time.time()
        with self._tlock: t.clear(); t.update(new)
        self._save_tasks(); self.audit(f"TASK EDITED: '{new['name']}' {self.task_when(new)}: {new['cmd']}")

    def delete_task(self, tid):
        t = self.get_task(tid)
        if not t: return False
        with self._tlock: self.tasks.remove(t)
        self._save_tasks(); self.audit(f"TASK DELETED: '{t['name']}'")
        return True

    def set_task_enabled(self, tid, on):
        t = self.get_task(tid)
        if not t: return False
        t["enabled"] = bool(on); t["last_run"] = time.time()
        self._save_tasks(); self.audit(f"TASK {'ENABLED' if on else 'DISABLED'}: '{t['name']}'")
        return True

    def run_task_now(self, tid):
        t = self.get_task(tid)
        if not t: return False
        threading.Thread(target=self._run_task, args=(t, True), daemon=True).start()
        return True

    def _due(self, t, now):
        if not t.get("enabled"): return False
        if t["kind"] == "interval":
            return now - t.get("last_run", 0) >= t["minutes"] * 60
        h, mi = (int(x) for x in t["time"].split(":"))
        sched = datetime.datetime.fromtimestamp(now).replace(hour=h, minute=mi, second=0, microsecond=0).timestamp()
        if now >= sched and t.get("last_run", 0) < sched:
            if now - sched > 1800:       # app was closed at that time: skip, do not run late
                t["last_run"] = sched; t["last_status"] = "missed"; self._save_tasks()
                self.audit(f"TASK MISSED (app was not running at {t['time']}): '{t['name']}'")
                return False
            return True
        return False

    def _run_task(self, t, manual=False):
        with self._tlock:
            if t["id"] in self._running_tasks: return
            self._running_tasks.add(t["id"])
        try:
            self.audit(f"TASK START{' (manual)' if manual else ''}: '{t['name']}': {t['cmd']}")
            r = self._execute(t["cmd"], 900, None)
            t["last_run"] = time.time(); t["last_status"] = r["status"]; t["last_exit"] = r["exit"]
            t["last_output"] = (r["stdout"] + r["stderr"])[-2000:]
            self._save_tasks()
            self.audit(f"TASK FINISHED: '{t['name']}' status={r['status']} exit={r['exit']} time={r['duration']}s")
            self.event("task_finished", name=t["name"], status=r["status"], exit=r["exit"], seconds=r["duration"],
                       output=(r["stdout"] + r["stderr"])[-300:])
        finally:
            with self._tlock: self._running_tasks.discard(t["id"])

    def _sched_loop(self):
        last_wall = time.time(); last_batt = 0
        while not self._quit.wait(SCHED_SEC):
            now = time.time()
            if now - last_wall > SCHED_SEC * 4 + 20:
                self.audit(f"PC resumed after about {int((now - last_wall) // 60)} min (sleep or freeze)")
                self.event("resumed_from_sleep", gap_seconds=int(now - last_wall))
            last_wall = now
            try:
                if now - last_batt >= 60:
                    last_batt = now; self._check_battery(self.battery_status())
                if self.st["paused"]:
                    continue
                for t in list(self.tasks):
                    if t.get("source") == "remote" and not self.st["controllers"]:
                        continue
                    if t["id"] not in self._running_tasks and self._due(t, now):
                        threading.Thread(target=self._run_task, args=(t,), daemon=True).start()
            except Exception as e:
                self.log(f"[scheduler] {e}")

    def _task_request(self, p, m):
        t = m.get("type"); cid = m.get("id")
        def reply(ok, msg="", **kw):
            try: self._send(p, dict(type="task_reply", id=cid, ok=ok, msg=msg, **kw))
            except Exception as e: self.log(f"[relay] could not send task reply: {e}")
        def brief(x):
            return {k: x.get(k) for k in ("id", "name", "cmd", "kind", "time", "minutes", "enabled", "source", "last_run", "last_status", "last_exit")}
        if self.st["paused"]:
            return reply(False, "Remote control is paused on the PC.")
        def consent(text, always=False):
            if not (always or self.needs_ask(p)): return True
            try: return bool(self.approve_cmd(text))
            except Exception: return False
        try:
            if t == "task_list":
                return reply(True, "", tasks=[brief(x) for x in self.tasks])
            if t == "task_add":
                k = m.get("kind"); w = m.get("time") if k == "daily" else m.get("minutes")
                tmp = {}; self._apply_when(tmp, k, w)    # validate before bothering the user
                label = f"daily at {tmp['time']}" if k == "daily" else f"every {tmp['minutes']} min"
                self.audit(f"TASK ADD REQUEST (remote): '{m.get('name')}' {label}: {m.get('cmd')}")
                if not consent(f"[مهمة مجدولة جديدة / new scheduled task from {p.get('ctl_name')}]\n{m.get('name')} ({label})\n{m.get('cmd')}", always=True):
                    self.audit("Task add DENIED by user"); return reply(False, "Denied by the PC user.")
                x = self.add_task(m.get("name"), m.get("cmd"), k, w, "remote")
                return reply(True, "added", task=brief(x))
            x = self.get_task(str(m.get("task_id", "")))
            if not x: return reply(False, "No such task id.")
            if t == "task_remove":
                self.delete_task(x["id"]); return reply(True, "removed")
            if t == "task_disable":
                self.set_task_enabled(x["id"], False); return reply(True, "disabled")
            if t == "task_enable":
                if not consent(f"[تفعيل مهمة / enable task]\n{x['name']}\n{x['cmd']}"): return reply(False, "Denied by the PC user.")
                self.set_task_enabled(x["id"], True); return reply(True, "enabled")
            if t == "task_run":
                if not consent(f"[تشغيل مهمة الآن / run task now]\n{x['name']}\n{x['cmd']}"): return reply(False, "Denied by the PC user.")
                self.run_task_now(x["id"]); return reply(True, "started")
        except ValueError as e:
            return reply(False, str(e))

    # ---------- site watch ----------
    def _site_request(self, p, m):
        t = m.get("type"); cid = m.get("id")
        def reply(ok, msg="", **kw):
            try: self._send(p, dict(type="site_reply", id=cid, ok=ok, msg=msg, **kw))
            except Exception as e: self.log(f"[relay] could not send site reply: {e}")
        if self.st["paused"]:
            return reply(False, "Remote control is paused on the PC.")
        try:
            if t == "site_list":
                return reply(True, "", sites=self.sites.list())
            if t == "site_add":
                lg = m.get("login") or None
                if lg is not None and not isinstance(lg, dict): return reply(False, "Bad login data.")
                sitewatch.check_url(str(m.get("url", "")))                     # validate before bothering the user
                kind = (lg or {}).get("kind")
                self.audit(f"SITE WATCH ADD REQUEST (remote): '{m.get('name')}' {m.get('url')} login={kind or 'no'}")
                txt = (f"[مراقبة موقع جديد / new site watch from {p.get('ctl_name')}]\n{m.get('name')}\n{m.get('url')}\n"
                       f"كل {m.get('interval') or sitewatch.DEFAULT_INTERVAL} دقيقة | تسجيل دخول: {'نعم (' + kind + ') - هيتخزن مشفّر على الجهاز ده بس' if kind else 'لا'}")
                try: okc = bool(self.approve_cmd(txt))
                except Exception: okc = False
                if not okc:
                    self.audit("Site watch add DENIED by user"); return reply(False, "Denied by the PC user.")
                s = self.sites.add(m.get("name"), m.get("url"), m.get("interval"), m.get("keyword", ""), lg)
                self.audit(f"SITE WATCH ADDED: {s['name']} login={kind or 'no'}")
                return reply(True, "added", site=self.sites.brief(s))
            sid = str(m.get("site_id", ""))
            s = self.sites.get(sid)
            if not s: return reply(False, "No such site id.")
            if t == "site_remove":
                self.sites.remove(sid); self.audit(f"SITE WATCH REMOVED: {s['name']}"); return reply(True, "removed")
            if t == "site_enable": self.sites.set_enabled(sid, True); return reply(True, "enabled")
            if t == "site_disable": self.sites.set_enabled(sid, False); return reply(True, "disabled")
            if t == "site_check":
                if self.needs_ask(p):
                    try: okc = bool(self.approve_cmd(f"[فحص موقع الآن / check site now]\n{s['name']}\n{s['url']}"))
                    except Exception: okc = False
                    if not okc: return reply(False, "Denied by the PC user.")
                r = self.sites.check(sid)
                return reply(True, "checked", result=r, site=self.sites.brief(self.sites.get(sid)))
        except ValueError as e:
            return reply(False, str(e))

    # ---------- battery ----------
    def battery_status(self):
        """(percent, on_ac) or None."""
        if not IS_WIN: return None
        try:
            import ctypes
            class SPS(ctypes.Structure):
                _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("r", ctypes.c_ubyte),
                            ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
            s = SPS()
            if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)) or s.pct == 255: return None
            return int(s.pct), s.ac == 1
        except Exception:
            return None

    def _check_battery(self, st):
        if not st: return
        pct, ac = st
        if pct <= LOW_BATT and not ac and not self._batt_low:
            self._batt_low = True; self.audit(f"Battery low: {pct}%"); self.event("battery_low", percent=pct)
        elif (ac or pct > LOW_BATT + 5) and self._batt_low:
            self._batt_low = False; self.event("battery_ok", percent=pct)
