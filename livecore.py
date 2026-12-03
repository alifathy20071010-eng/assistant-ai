# Live screen + remote control + power buttons (mixin for AgentCore).
# One "session" per controller. A session is approved once on the PC (if that controller has "ask" on), shows a
# visible indicator on the PC, ends on STOP / pause / revoke / idle / 30 min, and never outlives the app.
import os, io, time, json, hashlib, threading, base64
import inputdrv

MAX_LIVE_SEC = 30 * 60
IDLE_STREAM_SEC = 30            # phone pings every 10 s while watching
IDLE_CTRL_SEC = 120             # CLI sessions without a stream: each input counts as activity
MAX_OPS = 60
MAX_TEXT = 400
TIERS = [(560, 30), (720, 38), (900, 46), (1100, 54), (1400, 62), (1800, 70)]    # (max width, jpeg quality)
PERIODS = {"saver": 1.8, "auto": 1.0, "sharp": 0.8}
MAX_FRAME_B64 = 280000
NOCLEAN_MAX_BYTES = 40 * 1024 * 1024
PURGE_EVERY = 20
POWER_OPS = ("lock", "sleep", "restart", "shutdown", "cancel")
POWER_LABEL = {"lock": "قفل الجهاز / lock", "sleep": "سكون / sleep", "restart": "إعادة تشغيل / RESTART (بعد 30 ثانية)", "shutdown": "إيقاف التشغيل / SHUT DOWN (بعد 30 ثانية)", "cancel": "إلغاء إعادة التشغيل / cancel pending restart or shutdown"}


class LiveMixin:
    def _live_init(self):
        self._live = {}                       # sid -> session
        self._live_lock = threading.RLock()
        self._last_shot = {}                  # sid -> (w, h) of the last image shown to that controller
        self._purge_live_ok = None
        self._stream_thread = None
        self._last_purge_live = 0

    # ---------- helpers ----------
    def _reply(self, p, typ, cid=None, chan="", **kw):
        try:
            d = dict(type=typ, **kw)
            if cid is not None: d["id"] = cid
            self._send(p, d, chan)
        except Exception as e:
            self.log(f"[relay] could not send {typ}: {e}")

    def _consent(self, p, text):
        if not self.needs_ask(p): return True
        try: return bool(self.approve_cmd(text))
        except Exception: return False

    def live_active(self):
        with self._live_lock: return bool(self._live)

    def _live_ui(self):
        with self._live_lock:
            who = [{"who": s["name"], "mode": s["mode"], "stream": s["stream"], "since": s["started"]} for s in self._live.values()]
        try: self.ui_event("live", {"active": bool(who), "sessions": who})
        except Exception: pass

    def _session(self, sid):
        """Valid session for sid or None. Expires idle / over-long sessions."""
        with self._live_lock:
            s = self._live.get(sid)
        if not s: return None
        now = time.time()
        idle = IDLE_STREAM_SEC if s["stream"] else IDLE_CTRL_SEC
        if self.st["paused"]: self._live_end(sid, "remote control is paused"); return None
        if now - s["started"] > MAX_LIVE_SEC: self._live_end(sid, "30 minute limit (start again to continue)"); return None
        if now - s["seen"] > idle: self._live_end(sid, "the controller stopped responding"); return None
        return s

    def _live_end(self, sid, reason, notify=True):
        with self._live_lock:
            s = self._live.pop(sid, None)
        if not s: return False
        held = s.get("held") or set()
        if held:
            try:
                drv = inputdrv.driver()
                for b in sorted(held):
                    try: drv.up(b)
                    except Exception: pass
                self.log(f"[live] released held mouse button(s) on session end: {sorted(held)}")
            except Exception:
                pass
        self.audit(f"LIVE SESSION END ({s['name']}): {reason} | {s['frames']} frames, {s['bytes'] // 1024} KB, {s['inputs']} inputs")
        p = self.get_controller(sid)
        if p and notify:
            self._reply(p, "live_end", chan="v", reason=reason)
            try: self.event("live_ended", reason=reason, frames=s["frames"], kb=s["bytes"] // 1024)
            except Exception: pass
        self._live_ui()
        return True

    def live_end_all(self, reason):
        with self._live_lock: sids = list(self._live)
        for sid in sids: self._live_end(sid, reason)

    # ---------- screen ----------
    def _grab_image(self):
        from PIL import Image
        fake = os.environ.get("ASSISTANT_AI_FAKE_SHOT")
        if fake:
            return Image.open(fake).convert("RGB")
        from PIL import ImageGrab
        kw = {}
        if os.name != "nt" and os.environ.get("DISPLAY"): kw["xdisplay"] = os.environ["DISPLAY"]
        try: im = ImageGrab.grab(all_screens=True, **kw)
        except TypeError: im = ImageGrab.grab(**kw)
        return im.convert("RGB")

    @staticmethod
    def _jpeg(im, max_w, q):
        if im.width > max_w:
            im = im.resize((max_w, max(1, int(im.height * max_w / im.width))))
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=q); return buf.getvalue(), im.size

    # ---------- session start / stop ----------
    def _live_start(self, p, m):
        cid = m.get("id"); sid = p["sid"]
        def fail(msg): return self._reply(p, "live_error", cid, error=msg)
        if self.st["paused"]:
            self.audit("Live session refused (remote control is paused)")
            return fail("Remote control is paused on the PC.")
        mode = "control" if m.get("mode") == "control" else "view"
        stream = bool(m.get("stream", True))
        quality = m.get("quality") if m.get("quality") in PERIODS else "auto"
        try: drv = inputdrv.driver(); rect = drv.rect()
        except Exception as e:
            if mode == "control": return fail(f"Remote input is not available on this PC: {e}")
            rect = (0, 0, 0, 0)
        cur = self._session(sid)
        if cur and not (mode == "control" and cur["mode"] == "view"):
            cur["seen"] = time.time(); cur["stream"] = cur["stream"] or stream; cur["quality"] = quality; self._apply_quality(cur)
            if stream: self._ensure_stream()
            return self._reply(p, "live_ready", cid, **self._ready_info(cur, rect))
        self.audit(f"LIVE SESSION REQUESTED ({p.get('ctl_name')}): mode={mode} stream={stream}")
        txt = (f"[من: {p.get('ctl_name')}]\n[{'بث الشاشة + تحكم بالماوس والكيبورد' if mode == 'control' else 'مشاهدة الشاشة بث مباشر'} / live screen"
               f"{' + mouse and keyboard control' if mode == 'control' else ' (view only)'}]\nمدة أقصاها 30 دقيقة. زرار STOP بيوقفه فورا.")
        if not self._consent(p, txt):
            self.audit("Live session DENIED by user")
            return fail("Denied by the PC user.")
        now = time.time()
        s = {"sid": sid, "name": p.get("ctl_name") or "controller", "mode": mode, "stream": stream, "started": now, "seen": now,
             "quality": quality, "tier": 2, "cap": 5, "floor": 0, "period": PERIODS[quality], "frames": 0, "bytes": 0, "inputs": 0, "held": set(),
             "thumb": None, "last_send": 0, "lag": None, "good": 0, "n": 0, "last_note": 0}
        self._apply_quality(s)
        with self._live_lock: self._live[sid] = s
        self.audit(f"LIVE SESSION START ({s['name']}): mode={mode} stream={stream}")
        try: self.event("live_started", mode=mode, stream=stream)
        except Exception: pass
        self._live_ui()
        if stream: self._ensure_stream()
        self._reply(p, "live_ready", cid, **self._ready_info(s, rect))

    def _ready_info(self, s, rect):
        return {"screen": [rect[2], rect[3]], "mode": s["mode"], "stream": s["stream"], "max_min": MAX_LIVE_SEC // 60,
                "cleanup": self._purge_live_ok, "tiers": len(TIERS), "quality": s["quality"]}

    @staticmethod
    def _apply_quality(s):
        q = s["quality"]; s["period"] = PERIODS[q]
        s["cap"] = {"saver": 1, "auto": 4, "sharp": 5}[q]; s["floor"] = {"saver": 0, "auto": 0, "sharp": 3}[q]
        s["tier"] = max(s["floor"], min(s["cap"], s["tier"] if q == "auto" else {"saver": 1, "sharp": 4}[q]))

    def _live_msg(self, p, m):
        t = m.get("type"); sid = p["sid"]; cid = m.get("id")
        if t == "live_start":
            return self._live_start(p, m)
        s = self._session(sid)
        if t == "live_stop":
            self._live_end(sid, "stopped by the controller", notify=False)
            return self._reply(p, "live_stopped", cid)
        if not s:
            if t in ("live_ping", "live_stat", "live_cfg"):
                return self._reply(p, "live_end", chan="v", reason="no active session")
            return
        s["seen"] = time.time()
        if t == "live_stat":
            try: s["lag"] = float(m.get("ms", 0))
            except Exception: pass
        elif t == "live_cfg":
            if m.get("quality") in PERIODS: s["quality"] = m["quality"]; self._apply_quality(s)

    # ---------- streaming ----------
    def _ensure_stream(self):
        if self._stream_thread and self._stream_thread.is_alive(): return
        self._stream_thread = threading.Thread(target=self._stream_loop, daemon=True); self._stream_thread.start()

    def _stream_loop(self):
        while not self._quit.is_set():
            with self._live_lock: sess = [s for s in self._live.values() if s["stream"]]
            if not sess: return
            for s in sess:
                if self._session(s["sid"]) is None: continue
                try: self._stream_one(s)
                except Exception as e:
                    self.log(f"[live] {e}")
                    if time.time() - s["last_note"] > 5:
                        s["last_note"] = time.time()
                        p = self.get_controller(s["sid"])
                        if p: self._reply(p, "frame", chan="v", err=str(e)[:120])
            self._maybe_purge_live()
            self._quit.wait(0.15)

    def _maybe_purge_live(self):
        now = time.time()
        if now - self._last_purge_live < PURGE_EVERY or not self.relay: return
        self._last_purge_live = now
        try: self.relay.purge_live(); self._purge_live_ok = True
        except Exception as e:
            if self._purge_live_ok is None: self.log(f"[live] relay cleanup function missing: {str(e)[:80]}")
            self._purge_live_ok = False

    def _stream_one(self, s):
        now = time.time()
        if now - s["last_send"] < s["period"]: return
        p = self.get_controller(s["sid"])
        if not p: return
        if self._purge_live_ok is False and s["bytes"] > NOCLEAN_MAX_BYTES:
            return self._live_end(s["sid"], "stopped to protect your free Supabase space: run the new SQL (relay_purge_live) first")
        im = self._grab_image()
        thumb = im.resize((48, 27)).convert("L").tobytes()
        prev = s["thumb"]
        diff = 99 if prev is None else sum(abs(a - b) for a, b in zip(thumb, prev)) / len(thumb)
        if diff < 0.6 and prev is not None:
            if now - s["last_send"] < 5: return
            s["last_send"] = now; s["n"] += 1
            self._reply(p, "frame", chan="v", n=s["n"], same=True)          # keep-alive, a few bytes
            return
        s["thumb"] = thumb
        tier = s["tier"]
        for _ in range(4):
            jpg, size = self._jpeg(im, *TIERS[tier])
            b64 = base64.b64encode(jpg).decode()
            if len(b64) <= MAX_FRAME_B64 or tier == 0: break
            tier -= 1
        s["n"] += 1
        w, h = size
        self._last_shot[s["sid"]] = (w, h)
        t0 = time.time()
        self._reply(p, "frame", chan="v", n=s["n"], w=w, h=h, tier=tier, jpg=b64, q=TIERS[tier][1], kb=len(jpg) // 1024)
        post = (time.time() - t0) * 1000
        s["frames"] += 1; s["bytes"] += len(b64); s["last_send"] = time.time()
        cost = post + (s["lag"] if s["lag"] is not None else post)
        if s["quality"] == "auto":
            if cost > 2600 and s["tier"] > s["floor"]: s["tier"] -= 1; s["good"] = 0
            elif cost < 1000:
                s["good"] += 1
                if s["good"] >= 3 and s["tier"] < s["cap"]: s["tier"] += 1; s["good"] = 0
            else: s["good"] = 0
        if cost > s["period"] * 1000: s["last_send"] = time.time() + min(2.0, (cost / 1000 - s["period"]) * 0.5)

    # ---------- input ----------
    def _input_msg(self, p, m):
        cid = m.get("id"); sid = p["sid"]
        def err(msg):
            self.audit(f"Remote input refused: {msg}")
            self._reply(p, "input_error", cid, chan="" if cid is not None else "v", error=msg)
        if self.st["paused"]: return err("Remote control is paused on the PC.")
        s = self._session(sid)
        if not s or s["mode"] != "control": return err("No control session. Start live control first (it is approved on the PC).")
        ops = m.get("ops")
        if not isinstance(ops, list) or len(ops) > MAX_OPS: return err("Bad input batch.")
        s["seen"] = time.time()
        drv = inputdrv.driver(); x0, y0, W, H = drv.rect()
        ref = self._last_shot.get(sid) or (W, H)
        done = []; counts = {"move": 0}; typed = 0
        try:
            for o in ops:
                if not isinstance(o, dict): raise ValueError("Bad input op.")
                k = o.get("k")
                if k in ("move", "click", "down", "up") and ("nx" in o or "x" in o):
                    if "nx" in o: px, py = float(o["nx"]) * W, float(o["ny"]) * H
                    else:
                        r = o.get("ref") or ref; rw, rh = float(r[0]), float(r[1])
                        if rw <= 0 or rh <= 0: raise ValueError("Bad reference size.")
                        px, py = float(o["x"]) * W / rw, float(o["y"]) * H / rh
                    px = x0 + min(max(px, 0), W - 1); py = y0 + min(max(py, 0), H - 1)
                    drv.move(px, py)
                b = o.get("b", "left")
                if b not in ("left", "right", "middle"): raise ValueError("Bad button.")
                if k == "move": counts["move"] += 1
                elif k == "click":
                    n = int(o.get("n", 1))
                    if not 1 <= n <= 3: raise ValueError("Bad click count.")
                    drv.click(b, n); done.append(f"{'double ' if n == 2 else 'triple ' if n == 3 else ''}click {b}")
                elif k == "down": drv.down(b); s["held"].add(b); done.append(f"mouse down {b}")
                elif k == "up": drv.up(b); s["held"].discard(b); done.append(f"mouse up {b}")
                elif k == "scroll":
                    dy, dx = int(o.get("dy", 0)), int(o.get("dx", 0))
                    if abs(dy) > 6000 or abs(dx) > 6000: raise ValueError("Scroll too large.")
                    drv.scroll(dy, dx); done.append(f"scroll {dy},{dx}")
                elif k == "text":
                    t = str(o.get("s", ""))
                    if len(t) > MAX_TEXT: raise ValueError("Text too long.")
                    drv.text(t); typed += len(t)
                elif k == "key":
                    c = str(o.get("c", "")); drv.key(c); done.append(f"key {c}")
                else:
                    raise ValueError("Unknown input op.")
        except (ValueError, TypeError, KeyError, IndexError) as e:
            return err(str(e) or "Bad input.")
        except OSError as e:
            return err(str(e))
        s["inputs"] += len(ops)
        if counts["move"]: done.insert(0, f"{counts['move']} moves")
        if typed: done.append(f"typed {typed} chars")
        if done and set(done) != {f"{counts['move']} moves"}:
            self.audit(f"REMOTE INPUT ({s['name']}): " + ", ".join(done)[:240])
        if cid is not None: self._reply(p, "input_ok", cid, n=len(ops))

    # ---------- power ----------
    def _power_msg(self, p, m):
        cid = m.get("id"); op = m.get("op")
        def reply(ok, msg): self._reply(p, "power_reply", cid, ok=ok, msg=msg)
        if self.st["paused"]: return reply(False, "Remote control is paused on the PC.")
        if op not in POWER_OPS: return reply(False, "Unknown power action.")
        if op in ("restart", "shutdown") and m.get("confirm") is not True:
            return reply(False, "Confirmation required for restart and shutdown.")
        self.audit(f"POWER REQUEST ({p.get('ctl_name')}): {op}")
        if not self._consent(p, f"[من: {p.get('ctl_name')}]\n[{POWER_LABEL[op]}]"):
            self.audit(f"Power {op} DENIED by user"); return reply(False, "Denied by the PC user.")
        try:
            inputdrv.driver().power(op)
        except (OSError, ValueError) as e:
            self.audit(f"Power {op} failed: {e}"); return reply(False, str(e))
        self.audit(f"POWER DONE: {op}")
        try: self.event("power_action", op=op)
        except Exception: pass
        if op in ("restart", "shutdown"):
            try: self.ui_event("power", {"op": op, "at": time.time() + 30})
            except Exception: pass
        elif op == "cancel":
            try: self.ui_event("power", {"op": "cancel"})
            except Exception: pass
        reply(True, {"restart": "Restart in 30 seconds. Send cancel to abort.", "shutdown": "Shutdown in 30 seconds. Send cancel to abort.",
                     "cancel": "Cancelled.", "lock": "Locked.", "sleep": "Going to sleep."}[op])

    def power_cancel_local(self):
        """Called from the PC's own window (the countdown banner)."""
        try: inputdrv.driver().power("cancel"); self.audit("Pending restart/shutdown CANCELLED on the PC")
        except Exception as e: self.audit(f"Cancel failed: {e}")
