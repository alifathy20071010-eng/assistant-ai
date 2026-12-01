"""Assistant.AI PC agent core (no GUI). Pairs with a controller, runs approved PowerShell commands, logs everything."""
import os, sys, json, time, socket, getpass, platform, threading, subprocess, base64, uuid, signal
from pathlib import Path
import relay as R

VERSION = "1.0"
HEARTBEAT_SEC = 15
POLL_SEC = 2
PAIR_TTL = 600
MAX_OUT = 150000
IS_WIN = os.name == "nt"


def state_dir() -> Path:
    base = os.environ.get("ASSISTANT_AI_HOME") or os.path.join(os.environ.get("APPDATA", str(Path.home())), "AssistantAI")
    p = Path(base); p.mkdir(parents=True, exist_ok=True)
    return p


def shell_cmd(cmd: str):
    if os.environ.get("ASSISTANT_AI_SHELL") == "sh" or not IS_WIN:
        return ["sh", "-c", cmd]
    prefix = "[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ProgressPreference='SilentlyContinue';"
    enc = base64.b64encode((prefix + cmd).encode("utf-16-le")).decode()
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc]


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


class AgentCore:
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
        self._sess_last = 0
        self._last_err = ""
        self._last_hb = 0
        self._last_purge = 0
        self._thread = None
        self._configure_relay()

    # ---- state ----
    def _load(self):
        try:
            d = json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        d.setdefault("url", ""); d.setdefault("key", "")
        d.setdefault("device_name", socket.gethostname())
        d.setdefault("require_approval", False)
        d.setdefault("paused", False)
        d.setdefault("paired", None)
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

    def set_relay(self, url, key):
        self.st["url"], self.st["key"] = url.strip(), key.strip()
        self.save(); self._configure_relay()

    def configured(self):
        return self.relay is not None

    # ---- lifecycle ----
    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self.ui_event("status", self.status_text())

    def quit(self):
        self._quit.set(); self._kill_all()

    def status_text(self):
        if not self.configured():
            return "Relay not set up"
        if self.st["paused"]:
            return "PAUSED (remote control off)"
        if self.st["paired"]:
            return "Paired with: " + self.st["paired"].get("ctl_name", "controller")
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

    def unpair(self):
        self.st["paired"] = None; self.save()
        self._kill_all()
        self.audit("Unpaired: controller access removed")
        self.ui_event("status", self.status_text())

    # ---- controls ----
    def set_paused(self, v: bool):
        self.st["paused"] = bool(v); self.save()
        self.audit("Remote control " + ("PAUSED" if v else "RESUMED"))
        self.ui_event("status", self.status_text())

    def set_require_approval(self, v: bool):
        self.st["require_approval"] = bool(v); self.save()

    def emergency_stop(self):
        """Kill running commands and pause remote control until the user resumes."""
        self._stop_flag.set()
        self._kill_all()
        self.st["paused"] = True; self.save()
        self.audit("EMERGENCY STOP pressed: running commands killed, remote control paused")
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
            self._quit.wait(POLL_SEC)

    def _tick(self):
        if not self.relay:
            return
        now = time.time()
        if now - self._last_purge > 3600:
            self._last_purge = now
            try: self.relay.purge()
            except Exception: pass
        p = self.st["paired"]
        if p:
            if now - self._last_hb >= HEARTBEAT_SEC:
                self._last_hb = now
                self._send(p, {"type": "heartbeat", "paused": self.st["paused"]})
            for row in self.relay.fetch(p["sid"], self._sess_last, not_sender="p"):
                self._sess_last = max(self._sess_last, row["id"])
                self._handle(p, row["payload"])
        elif self.pending:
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

    def _send(self, p, obj):
        obj = dict(obj); obj["seq"] = int(time.time() * 1000); obj["ts"] = time.time()
        self.relay.send(p["sid"], "p", R.seal(p["k_p2c"], obj, p["sid"] + "p"))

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
        ok = False
        try:
            ok = bool(self.approve_pair(name, code_sas))
        except Exception:
            ok = False
        if not ok:
            self.relay.send(ch, "p", json.dumps({"t": "pair_denied"}))
            self.audit("Pairing DENIED by user")
            self.ui_event("status", self.status_text())
            return True
        sess = R.derive_session(R.dh(pend["sk"], ctl_pk), pend["code"])
        sess.update({"ctl_pk": R.b64e(ctl_pk), "ctl_name": name, "last_seq": 0, "since": time.strftime("%Y-%m-%d %H:%M"),
                     "fp": R.fingerprint(ctl_pk)})
        self.st["paired"] = sess; self.save()
        self._sess_last = 0
        blob = R.seal(sess["k_p2c"], {"type": "paired", "device": self.st["device_name"], "ts": time.time()}, sess["sid"] + "p")
        self.relay.send(ch, "p", json.dumps({"t": "pair_ok", "enc": blob}))
        self.audit(f"Pairing ALLOWED: controller '{name}' (fingerprint {sess['fp']})")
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

    def info(self):
        return {"agent": "Assistant.AI " + VERSION, "hostname": socket.gethostname(), "user": getpass.getuser(),
                "os": platform.platform(), "cwd": os.getcwd(), "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "paused": self.st["paused"], "require_approval": self.st["require_approval"],
                "home": str(Path.home())}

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
        self.audit("COMMAND RECEIVED: " + cmd)
        if self.st["require_approval"]:
            ok = False
            try: ok = bool(self.approve_cmd(cmd))
            except Exception: pass
            if not ok:
                self.audit("Command DENIED by user")
                return reply(stdout="", stderr="Denied by the PC user.", exit=-2, status="denied")
        if cwd and not os.path.isdir(cwd):
            return reply(stdout="", stderr=f"cwd not found: {cwd}", exit=-4, status="error")
        t0 = time.time(); status = "done"
        try:
            kw = {}
            if IS_WIN: kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            else: kw["start_new_session"] = True
            proc = subprocess.Popen(shell_cmd(cmd), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, **kw)
        except Exception as e:
            self.audit(f"Could not start command: {e}")
            return reply(stdout="", stderr=str(e), exit=-1, status="error")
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
        if status == "done" and self._stop_flag.is_set():
            status = "stopped"
        so = out.decode("utf-8", "replace"); se = err.decode("utf-8", "replace")
        if len(so) > MAX_OUT: so = so[:MAX_OUT] + "\n...(truncated)"
        if len(se) > MAX_OUT: se = se[:MAX_OUT] + "\n...(truncated)"
        dur = round(time.time() - t0, 2)
        self.audit(f"COMMAND FINISHED: status={status} exit={proc.returncode} time={dur}s stdout={len(so)}B stderr={len(se)}B")
        reply(stdout=so, stderr=se, exit=proc.returncode, status=status, duration=dur)
