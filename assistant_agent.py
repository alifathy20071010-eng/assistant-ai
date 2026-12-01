"""Assistant.AI - PC agent window (tkinter, purple theme). Every remote command is shown here before it runs."""
import os, sys, time, queue, threading, subprocess, tkinter as tk
from tkinter import messagebox, scrolledtext
import agent_core

try:
    import qrcode
    from PIL import ImageTk
except Exception:
    qrcode = None

# ---- theme: deep violet, one purple accent ----
BG = "#150826"; SIDE = "#1b0b31"; CARD = "#22103a"; INPUT = "#170a2b"; LINE = "#3a1f5e"
FG = "#f3eaff"; MUTED = "#a595c4"
ACC = "#a855f7"; ACC_H = "#bb7bfa"; ACC_D = "#7c3aed"
OK = "#3ddc84"; WARN = "#f5a524"; DANGER = "#e5303d"; DANGER_H = "#f04a56"; INFO = "#8fb4ff"
FONT = "Segoe UI"; MONO = "Consolas"


def flat_button(parent, text, cmd, kind="ghost", **kw):
    colors = {"primary": (ACC_D, ACC, "white"), "danger": (DANGER, DANGER_H, "white"), "ghost": (LINE, "#4b2a78", FG)}
    bg, hov, fg = colors[kind]
    b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, activebackground=hov, activeforeground=fg,
                  relief="flat", bd=0, cursor="hand2", font=(FONT, 10, "bold"), padx=14, pady=6, **kw)
    b.bind("<Enter>", lambda e: b.config(bg=hov)); b.bind("<Leave>", lambda e: b.config(bg=bg))
    return b


def card(parent, title, expand=False, pady=6):
    outer = tk.Frame(parent, bg=LINE)
    outer.pack(fill="both" if expand else "x", expand=expand, padx=(0, 0), pady=pady)
    inner = tk.Frame(outer, bg=CARD); inner.pack(fill="both", expand=True, padx=1, pady=1)
    top = tk.Frame(inner, bg=CARD); top.pack(fill="x", padx=16, pady=(12, 4))
    tk.Label(top, text="◆", bg=CARD, fg=ACC, font=(FONT, 11)).pack(side="left")
    tk.Label(top, text=title, bg=CARD, fg=FG, font=(FONT, 12, "bold")).pack(side="left", padx=8)
    body = tk.Frame(inner, bg=CARD); body.pack(fill="both", expand=True, padx=16, pady=(2, 14))
    return outer, top, body


def entry(parent, var, show=None):
    return tk.Entry(parent, textvariable=var, show=show, bg=INPUT, fg=FG, insertbackground=FG, relief="flat",
                    font=(FONT, 10), highlightthickness=1, highlightbackground=LINE, highlightcolor=ACC)


def draw_robot(c, size=150):
    """Simple cute robot avatar on a canvas."""
    c.delete("all"); m = size // 2
    for r, col in ((72, "#2a1250"), (66, "#34186a")):
        c.create_oval(m - r, m - r, m + r, m + r, fill=col, outline="")
    c.create_oval(m - 66, m + 34, m + 66, m + 52, outline=ACC, width=2)            # orbit ring
    c.create_line(m, m - 62, m, m - 46, fill="#cbb8ee", width=3)                    # antenna
    c.create_oval(m - 6, m - 70, m + 6, m - 58, fill="#4de2ff", outline="")
    c.create_oval(m - 56, m - 20, m - 40, m + 12, fill=ACC_D, outline="#d9b8ff", width=2)   # ear cups
    c.create_oval(m + 40, m - 20, m + 56, m + 12, fill=ACC_D, outline="#d9b8ff", width=2)
    c.create_arc(m - 50, m - 62, m + 50, m + 10, start=0, extent=180, style="arc", outline="#d9b8ff", width=4)  # headband
    c.create_oval(m - 44, m - 48, m + 44, m + 36, fill="#f1ecfb", outline="#cfc3ea", width=2)  # head
    c.create_oval(m - 34, m - 34, m + 34, m + 24, fill="#0b1030", outline="#2b3170", width=2)  # visor
    for ex in (-15, 15):
        c.create_oval(m + ex - 10, m - 20, m + ex + 10, m, fill="#1d6fa8", outline="")
        c.create_oval(m + ex - 7, m - 17, m + ex + 7, m - 3, fill="#55e6ff", outline="")
    c.create_arc(m - 8, m + 2, m + 8, m + 16, start=200, extent=140, style="arc", outline="#55e6ff", width=2)  # smile
    c.create_oval(m - 24, m + 38, m + 24, m + 62, fill="#f1ecfb", outline="#cfc3ea", width=2)     # body
    c.create_oval(m - 5, m + 44, m + 5, m + 54, fill="#55e6ff", outline="")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Assistant.AI")
        self.geometry("1120x780"); self.minsize(980, 700); self.configure(bg=BG)
        self.q = queue.Queue()
        self.core = agent_core.AgentCore(lambda s: self.q.put(("log", s)), lambda k, d: self.q.put((k, d)),
                                         self.ask_cmd, self.ask_pair)
        self._code = None; self._qr = None; self._clock = ""
        self._build()
        self.core.start()
        self.after(150, self.poll)
        self.refresh_status()
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # prompts from worker threads
    def _ask(self, kind, *args):
        ev, box = threading.Event(), {}
        self.q.put((kind, args, ev, box)); ev.wait()
        return box.get("ok", False)

    def ask_cmd(self, cmd): return self._ask("ask_cmd", cmd)
    def ask_pair(self, name, sas): return self._ask("ask_pair", name, sas)

    # ---------- layout ----------
    def _build(self):
        self.columnconfigure(1, weight=1); self.rowconfigure(0, weight=1)
        side = tk.Frame(self, bg=SIDE, width=230); side.grid(row=0, column=0, sticky="ns", padx=(10, 0), pady=10)
        side.pack_propagate(False)
        cv = tk.Canvas(side, width=150, height=150, bg=SIDE, highlightthickness=0); cv.pack(pady=(22, 6)); draw_robot(cv)
        tk.Label(side, text="Assistant.AI", bg=SIDE, fg=FG, font=(FONT, 15, "bold")).pack()
        tk.Label(side, text="Your AI Pairing\nCompanion", bg=SIDE, fg=MUTED, font=(FONT, 10)).pack(pady=(2, 18))
        self.nav = {}
        for name, icon in (("Home", "⌂"), ("Settings", "⚙"), ("Logs", "☰"), ("About", "ⓘ")):
            l = tk.Label(side, text=f"  {icon}   {name}", anchor="w", bg=SIDE, fg=FG, font=(FONT, 12), padx=14, pady=10, cursor="hand2")
            l.pack(fill="x", padx=14, pady=3)
            l.bind("<Button-1>", lambda e, n=name: self.show_page(n))
            l.bind("<Enter>", lambda e, n=name: self.nav[n].config(bg=ACC_D if self.page == n else "#2a1250"))
            l.bind("<Leave>", lambda e, n=name: self.nav[n].config(bg=ACC_D if self.page == n else SIDE))
            self.nav[name] = l

        main = tk.Frame(self, bg=BG); main.grid(row=0, column=1, sticky="nsew", padx=14, pady=10)
        head = tk.Frame(main, bg=BG); head.pack(fill="x", pady=(2, 8))
        tk.Label(head, text="Assistant", font=(FONT, 26, "bold"), bg=BG, fg=FG).pack(side="left")
        tk.Label(head, text=".AI", font=(FONT, 26, "bold"), bg=BG, fg=ACC).pack(side="left")
        self.pill = tk.Label(head, text="", font=(FONT, 10, "bold"), bg="#12301f", fg=OK, padx=14, pady=5)
        self.pill.pack(side="left", padx=18)
        flat_button(head, "■  STOP", self.core.emergency_stop, "danger").pack(side="right")
        self.pages = {n: tk.Frame(main, bg=BG) for n in ("Home", "Settings", "Logs", "About")}
        self._build_home(self.pages["Home"]); self._build_settings(self.pages["Settings"])
        self._build_logs(self.pages["Logs"]); self._build_about(self.pages["About"])

        bar = tk.Frame(self, bg=SIDE, height=40); bar.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=(0, 10))
        self.dot = tk.Label(bar, text="●", bg=SIDE, fg=OK, font=(FONT, 12)); self.dot.pack(side="left", padx=(16, 4), pady=8)
        self.st_lbl = tk.Label(bar, text="Status: Running", bg=SIDE, fg=OK, font=(FONT, 10, "bold")); self.st_lbl.pack(side="left")
        tk.Label(bar, text="|", bg=SIDE, fg=LINE).pack(side="left", padx=14)
        self.srv_lbl = tk.Label(bar, text="Server: -", bg=SIDE, fg=INFO, font=(FONT, 10, "bold")); self.srv_lbl.pack(side="left")
        self.clock_lbl = tk.Label(bar, text="", bg=SIDE, fg=MUTED, font=(FONT, 10)); self.clock_lbl.pack(side="right", padx=16)
        self.page = "Home"; self.show_page("Home")

    def _build_home(self, f):
        _, top, rf = card(f, "Project URL")
        self.url = tk.StringVar(value=self.core.st["url"]); self.key = tk.StringVar(value=self.core.st["key"])
        rf.columnconfigure(1, weight=1)
        entry(rf, self.url).grid(row=0, column=0, columnspan=2, sticky="ew", pady=3, ipady=5)
        flat_button(rf, "Copy URL", lambda: self.clip(self.url.get())).grid(row=0, column=2, padx=(10, 0))
        tk.Label(rf, text="anon / publishable key", bg=CARD, fg=MUTED, font=(FONT, 9)).grid(row=1, column=0, sticky="w", pady=3, padx=(0, 10))
        entry(rf, self.key, show="•").grid(row=1, column=1, sticky="ew", pady=3, ipady=5)
        flat_button(rf, "✓  Test Connection", self.save_relay, "primary").grid(row=1, column=2, padx=(10, 0))

        _, top, pf = card(f, "Pairing")
        row = tk.Frame(pf, bg=CARD); row.pack(fill="x")
        flat_button(row, "+  Create pairing code", self.make_code, "primary").pack(side="left")
        flat_button(row, "Copy pairing text", self.copy_code).pack(side="left", padx=8)
        flat_button(row, "Unpair", self.unpair).pack(side="left")
        self.code_lbl = tk.Label(row, text="", font=(MONO, 15, "bold"), bg="#12301f", fg=OK, padx=14, pady=4)
        self.code_lbl.pack(side="right")
        mid = tk.Frame(pf, bg=CARD); mid.pack(fill="x", pady=(12, 0))
        left = tk.Frame(mid, bg=CARD); left.pack(side="left", fill="both", expand=True)
        tk.Label(left, text="Pairing text (send it to whoever will control this PC)", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w")
        self.pstr = tk.Text(left, height=5, wrap="char", bg=INPUT, fg=MUTED, relief="flat", font=(MONO, 9),
                            highlightthickness=1, highlightbackground=LINE, insertbackground=FG)
        self.pstr.pack(fill="x", pady=(4, 0))
        self.qr_lbl = tk.Label(mid, bg=CARD, fg=MUTED, font=(FONT, 9), text="QR appears here", width=22, height=9)
        self.qr_lbl.pack(side="right", padx=(14, 0))

        outer, top, lf = card(f, "Console", expand=True, pady=(6, 0))
        self.ask_var = tk.BooleanVar(value=self.core.st["require_approval"])
        self.auto_var = tk.BooleanVar(value=True)
        self.pause_btn = flat_button(top, "Pause / Resume", self.toggle_pause); self.pause_btn.pack(side="right")
        flat_button(top, "Clear", lambda: self.log.delete("1.0", "end")).pack(side="right", padx=8)
        for var, txt, cmd in ((self.ask_var, "Ask before each command", lambda: self.core.set_require_approval(self.ask_var.get())),
                              (self.auto_var, "Auto scroll", None)):
            tk.Checkbutton(top, text=txt, variable=var, command=cmd, bg=CARD, fg=FG, selectcolor=INPUT, activebackground=CARD,
                           activeforeground=FG, font=(FONT, 9), bd=0, highlightthickness=0).pack(side="right", padx=6)
        self.log = scrolledtext.ScrolledText(lf, height=9, bg=INPUT, fg="#c9bde6", font=(MONO, 10), relief="flat",
                                             highlightthickness=1, highlightbackground=LINE, insertbackground=FG, padx=8, pady=6)
        self.log.pack(fill="both", expand=True)
        for tag, col in (("info", INFO), ("cmd", WARN), ("ok", OK), ("bad", DANGER_H)):
            self.log.tag_config(tag, foreground=col)
        self.add_log(f"Assistant.AI agent {agent_core.VERSION}. Log file: {self.core.audit_file}")

    def _build_settings(self, f):
        _, _, b = card(f, "Safety")
        tk.Checkbutton(b, text="Ask me before every command", variable=self.ask_var, bg=CARD, fg=FG, selectcolor=INPUT,
                       activebackground=CARD, activeforeground=FG, font=(FONT, 11), bd=0, highlightthickness=0,
                       command=lambda: self.core.set_require_approval(self.ask_var.get())).pack(anchor="w")
        tk.Label(b, text="When on, a window asks you to allow each command before it runs.", bg=CARD, fg=MUTED,
                 font=(FONT, 9)).pack(anchor="w", pady=(2, 10))
        r = tk.Frame(b, bg=CARD); r.pack(anchor="w")
        flat_button(r, "Pause / Resume remote control", self.toggle_pause).pack(side="left")
        flat_button(r, "Unpair", self.unpair).pack(side="left", padx=8)
        _, _, b = card(f, "Data")
        tk.Label(b, text=f"Settings, keys and audit log are stored in:\n{self.core.dir}", bg=CARD, fg=FG, font=(FONT, 10),
                 justify="left").pack(anchor="w", pady=(0, 8))
        flat_button(b, "Open folder", self.open_folder).pack(anchor="w")

    def _build_logs(self, f):
        _, top, b = card(f, "Audit log file (audit.log)", expand=True, pady=0)
        flat_button(top, "Refresh", self.load_logs).pack(side="right")
        self.file_log = scrolledtext.ScrolledText(b, bg=INPUT, fg="#c9bde6", font=(MONO, 10), relief="flat",
                                                  highlightthickness=1, highlightbackground=LINE, padx=8, pady=6)
        self.file_log.pack(fill="both", expand=True)

    def _build_about(self, f):
        _, _, b = card(f, "About Assistant.AI")
        txt = (f"Assistant.AI PC agent, version {agent_core.VERSION}\n\n"
               "It lets the controller you paired with run PowerShell commands on this PC.\n"
               "- Pairing needs your Allow, and both sides must show the same verification number.\n"
               "- Every command appears in the Console before it runs and is saved in audit.log.\n"
               "- STOP kills running commands and turns remote control off until you press Resume.\n"
               "- Traffic is end-to-end encrypted; the relay server only sees scrambled data.\n"
               "- The agent never starts by itself and stops when you close this window.")
        tk.Label(b, text=txt, bg=CARD, fg=FG, font=(FONT, 11), justify="left").pack(anchor="w")

    # ---------- helpers ----------
    def show_page(self, name):
        self.page = name
        for n, p in self.pages.items():
            p.pack_forget()
        self.pages[name].pack(fill="both", expand=True)
        for n, l in self.nav.items():
            l.config(bg=ACC_D if n == name else SIDE, fg="white" if n == name else FG)
        if name == "Logs":
            self.load_logs()

    def load_logs(self):
        try:
            lines = open(self.core.audit_file, encoding="utf-8", errors="replace").read().splitlines()[-500:]
        except Exception:
            lines = ["(no audit log yet)"]
        self.file_log.delete("1.0", "end"); self.file_log.insert("end", "\n".join(lines)); self.file_log.see("end")

    def open_folder(self):
        try:
            if os.name == "nt": os.startfile(str(self.core.dir))
            else: subprocess.Popen(["xdg-open", str(self.core.dir)])
        except Exception as e:
            messagebox.showinfo("Assistant.AI", str(self.core.dir))

    def clip(self, text):
        self.clipboard_clear(); self.clipboard_append(text)

    def add_log(self, line):
        if "COMMAND RECEIVED" in line: tag, lv = "cmd", "CMD"
        elif "DENIED" in line or "STOP" in line or "[security]" in line or "refused" in line: tag, lv = "bad", "WARN"
        elif "ALLOWED" in line or "status=done" in line: tag, lv = "ok", "SUCCESS"
        else: tag, lv = "info", "INFO"
        self.log.insert("end", f"{lv:<8}{line}\n", tag)
        if self.auto_var.get() if hasattr(self, "auto_var") else True:
            self.log.see("end")

    def refresh_status(self):
        t = self.core.status_text()
        paused = "PAUSED" in t
        self.pill.config(text=("● " + t) if True else t, bg="#3a2a0a" if paused else ("#12301f" if "Paired" in t else LINE),
                         fg=WARN if paused else (OK if "Paired" in t else MUTED))
        self.pause_btn.config(text="▶  Resume" if paused else "❚❚  Pause")
        self.dot.config(fg=WARN if paused else OK); self.st_lbl.config(text="Status: " + ("Paused" if paused else "Running"), fg=WARN if paused else OK)
        if not self.core.configured(): srv, col = "Not set up", MUTED
        elif self.core._last_err: srv, col = "Offline", DANGER_H
        else: srv, col = "Online", INFO
        self.srv_lbl.config(text="Server: " + srv, fg=col)
        now = time.strftime("%H:%M     %d/%m/%Y")
        if now != self._clock:
            self._clock = now; self.clock_lbl.config(text="🕒 " + now)

    # ---------- actions (same behavior as before) ----------
    def save_relay(self):
        self.core.set_relay(self.url.get(), self.key.get())
        try:
            self.core.relay.test(); messagebox.showinfo("Assistant.AI", "الاتصال شغال ✅")
        except Exception as e:
            messagebox.showerror("Assistant.AI", f"الاتصال فشل:\n{e}\n\nتأكد إنك شغّلت ملف SQL وإن الـ URL والـ key صح.")
        self.refresh_status()

    def make_code(self):
        if not self.core.configured():
            return messagebox.showwarning("Assistant.AI", "احفظ بيانات الـ Relay الأول (اضغط Test Connection).")
        if self.core.st["paired"] and not messagebox.askyesno("Assistant.AI", "فيه جهاز متوصل بالفعل. تعمل pairing جديد وتشيله؟"):
            return
        try:
            code, s = self.core.start_pairing()
        except Exception as e:
            return messagebox.showerror("Assistant.AI", str(e))
        self._code = s
        self.code_lbl.config(text="✔ " + code)
        self.pstr.delete("1.0", "end"); self.pstr.insert("end", s)
        if qrcode:
            try:
                q = qrcode.QRCode(box_size=4, border=2, error_correction=qrcode.constants.ERROR_CORRECT_L)
                q.add_data(s); q.make(fit=True)
                img = q.make_image(fill_color="black", back_color="white").convert("RGB")
                from PIL import Image
                img = img.resize((170, 170), Image.NEAREST)
                self._qr = ImageTk.PhotoImage(img); self.qr_lbl.config(image=self._qr, text="", width=170, height=170)
            except Exception:
                self.qr_lbl.config(image="", text="(QR failed, use the text)", width=22, height=9)
        else:
            self.qr_lbl.config(image="", text="(install qrcode for a QR,\nthe text above works)", width=22, height=9)
        self.copy_code()
        self.refresh_status()

    def copy_code(self):
        if self._code:
            self.clip(self._code)

    def unpair(self):
        if messagebox.askyesno("Assistant.AI", "تشيل صلاحية الجهاز المتوصل؟"):
            self.core.unpair()

    def toggle_pause(self):
        self.core.set_paused(not self.core.st["paused"])

    def poll(self):
        try:
            while True:
                m = self.q.get_nowait()
                if m[0] == "log":
                    self.add_log(m[1])
                elif m[0] == "status":
                    self.refresh_status()
                elif m[0] == "ask_pair":
                    name, sas = m[1]
                    m[3]["ok"] = messagebox.askyesno("طلب ربط جديد",
                        f"الجهاز '{name}' عايز يتحكم في الكمبيوتر ده.\n\nرقم التحقق:  {sas}\n\n"
                        "اسمح بس لو نفس الرقم ده ظاهر عند اللي بيدير (اللي بعتلك الكود).\n\nتسمح (Allow)؟", icon="warning")
                    m[2].set()
                elif m[0] == "ask_cmd":
                    m[3]["ok"] = messagebox.askyesno("أمر جديد", "الأمر ده عايز يتنفذ على جهازك:\n\n" + m[1][0][:1500] + "\n\nتسمح؟")
                    m[2].set()
        except queue.Empty:
            pass
        self.refresh_status()
        self.after(200, self.poll)

    def on_close(self):
        if messagebox.askyesno("Assistant.AI", "لو قفلت البرنامج التحكم عن بعد هيقف. تقفل؟"):
            self.core.quit(); self.destroy()


if __name__ == "__main__":
    App().mainloop()
