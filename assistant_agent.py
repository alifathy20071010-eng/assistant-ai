"""Assistant.AI - PC agent window (tkinter, purple theme). Every remote command is shown here before it runs."""
import os, sys, time, queue, threading, subprocess, tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
import agent_core

try:
    import qrcode
    from PIL import ImageTk
except Exception:
    qrcode = None

# ---- theme: deep violet, one purple accent ----
BG = "#1a1714"; SIDE = "#161310"; CARD = "#211e1a"; INPUT = "#12100d"; LINE = "#3d342d"
FG = "#ece6dd"; MUTED = "#9b9285"
ACC = "#d97757"; ACC_H = "#e8946f"; ACC_D = "#d97757"; ACC_DEEP = "#b85f42"
OK = "#7dc98f"; WARN = "#e5b567"; DANGER = "#e5645a"; DANGER_H = "#f07d73"; INFO = "#8fb4d8"
OK_BG = "#1b2a20"; HOVER = "#2a2520"; LOGFG = "#d8d0c4"
FONT = "Consolas"; MONO = "Consolas"


def flat_button(parent, text, cmd, kind="ghost", **kw):
    colors = {"primary": (ACC, ACC_H, "#1a1714"), "danger": (CARD, "#3a1f1c", DANGER_H), "ghost": (CARD, HOVER, FG)}
    bg, hov, fg = colors[kind]
    b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, activebackground=hov, activeforeground=fg,
                  relief="flat", bd=0, cursor="hand2", font=(FONT, 10, "bold"), padx=14, pady=6, **kw)
    b.config(highlightthickness=1, highlightbackground=(DANGER if kind == "danger" else (ACC if kind == "primary" else LINE)), highlightcolor=ACC)
    b.bind("<Enter>", lambda e: b.config(bg=hov)); b.bind("<Leave>", lambda e: b.config(bg=bg))
    return b


def card(parent, title, expand=False, pady=6):
    outer = tk.Frame(parent, bg="#5a3b30")
    outer.pack(fill="both" if expand else "x", expand=expand, padx=(0, 0), pady=pady)
    inner = tk.Frame(outer, bg=CARD); inner.pack(fill="both", expand=True, padx=1, pady=1)
    top = tk.Frame(inner, bg=CARD); top.pack(fill="x", padx=16, pady=(12, 4))
    tk.Label(top, text=title, bg=CARD, fg=MUTED, font=(FONT, 12)).pack(side="left")
    body = tk.Frame(inner, bg=CARD); body.pack(fill="both", expand=True, padx=16, pady=(2, 14))
    return outer, top, body


def entry(parent, var, show=None):
    return tk.Entry(parent, textvariable=var, show=show, bg=INPUT, fg=FG, insertbackground=FG, relief="flat",
                    font=(FONT, 10), highlightthickness=1, highlightbackground=LINE, highlightcolor=ACC)


def draw_bear(c, size=150):
    """Flat orange teddy bear on a canvas (round ears, belly with the asterisk logo, small smile)."""
    c.delete("all"); m = size // 2; k = size / 150.0
    def o(x1, y1, x2, y2, **kw): c.create_oval(m + x1 * k, m + y1 * k, m + x2 * k, m + y2 * k, **kw)
    BODY = "#dc7a58"; DARK = "#b85f42"; LIGHT = "#f4cdb8"
    o(-52, -62, -14, -26, fill=BODY, outline=""); o(14, -62, 52, -26, fill=BODY, outline="")      # ears
    o(-44, -55, -22, -33, fill=DARK, outline=""); o(22, -55, 44, -33, fill=DARK, outline="")      # inner ears
    o(-58, 10, -22, 56, fill=BODY, outline=""); o(22, 10, 58, 56, fill=BODY, outline="")          # arms
    o(-44, 4, 44, 72, fill=BODY, outline="")                                                      # body
    o(-26, 62, 6, 80, fill=BODY, outline=""); o(-6, 62, 26, 80, fill=BODY, outline="")           # feet
    o(-40, 66, -16, 80, fill=DARK, outline=""); o(16, 66, 40, 80, fill=DARK, outline="")
    o(-26, 14, 26, 62, fill="#e9906f", outline="")                                                # belly
    c.create_text(m, m + 38 * k, text="\u274b", fill="#2a1a14", font=("Segoe UI Symbol", max(8, int(18 * k))))
    o(-48, -56, 48, 24, fill=BODY, outline="")                                                    # head
    o(-18, -14, 18, 20, fill=LIGHT, outline="")                                                   # muzzle
    o(-30, -12, -20, -3, fill="#e8906f", outline=""); o(20, -12, 30, -3, fill="#e8906f", outline="")  # cheeks
    o(-22, -30, -14, -20, fill="#1a1210", outline=""); o(14, -30, 22, -20, fill="#1a1210", outline="")  # eyes
    o(-18, -28, -16, -26, fill="white", outline=""); o(18, -28, 20, -26, fill="white", outline="")
    o(-6, -8, 6, 0, fill="#1a1210", outline="")                                                   # nose
    c.create_arc(m - 10 * k, m - 4 * k, m + 10 * k, m + 12 * k, start=200, extent=140, style="arc", outline="#1a1210", width=2)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Assistant.AI")
        self.geometry("1120x820"); self.minsize(980, 700); self.configure(bg=BG)
        self.q = queue.Queue()
        self.core = agent_core.AgentCore(lambda s: self.q.put(("log", s)), lambda k, d: self.q.put((k, d)),
                                         self.ask_cmd, self.ask_pair)
        self._code = None; self._qr = None; self._clock = ""
        self._build()
        self.core.start()
        self.after(150, self.poll)
        self.refresh_status(); self.refresh_controllers()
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
        tk.Label(side, text="\u274b", bg=SIDE, fg=ACC, font=(FONT, 34)).pack(pady=(26, 22))
        self.nav = {}; self.navbar = {}
        for name in ("Home", "Tasks", "Settings", "Logs", "About"):
            row = tk.Frame(side, bg=SIDE, cursor="hand2"); row.pack(fill="x", pady=1)
            bar = tk.Frame(row, bg=SIDE, width=3); bar.pack(side="left", fill="y")
            l = tk.Label(row, text=name, anchor="w", bg=SIDE, fg=MUTED, font=(FONT, 13), padx=18, pady=9, cursor="hand2")
            l.pack(side="left", fill="x", expand=True)
            for w in (row, l, bar):
                w.bind("<Button-1>", lambda e, n=name: self.show_page(n))
            l.bind("<Enter>", lambda e, n=name: self.nav[n].config(bg=HOVER) if self.page != n else None)
            l.bind("<Leave>", lambda e, n=name: self.nav[n].config(bg=HOVER if self.page == n else SIDE))
            self.nav[name] = l; self.navbar[name] = bar

        main = tk.Frame(self, bg=BG); main.grid(row=0, column=1, sticky="nsew", padx=14, pady=10)
        head = tk.Frame(main, bg=BG); head.pack(fill="x", pady=(2, 8))
        tk.Label(head, text="\u274b Assistant.AI", font=(FONT, 22), bg=BG, fg=ACC).pack(side="left")
        flat_button(head, "\u25a0  STOP", self.core.emergency_stop, "danger").pack(side="right")
        self.pill = tk.Label(main, text="", font=(FONT, 11), bg=OK_BG, fg=OK, padx=14, pady=4, highlightthickness=1, highlightbackground="#2f5a3d")
        self.pill.pack(anchor="w", pady=(0, 8))
        self.pages = {n: tk.Frame(main, bg=BG) for n in ("Home", "Tasks", "Settings", "Logs", "About")}
        self._build_home(self.pages["Home"]); self._build_tasks(self.pages["Tasks"]); self._build_settings(self.pages["Settings"])
        self._build_logs(self.pages["Logs"]); self._build_about(self.pages["About"])

        bar = tk.Frame(self, bg=BG, height=40, highlightthickness=0); bar.grid(row=1, column=0, columnspan=2, sticky="ew", padx=10, pady=(0, 10))
        self.dot = tk.Label(bar, text="●", bg=BG, fg=OK, font=(FONT, 12)); self.dot.pack(side="left", padx=(16, 4), pady=8)
        self.st_lbl = tk.Label(bar, text="Status: Running", bg=BG, fg=OK, font=(FONT, 11)); self.st_lbl.pack(side="left")
        tk.Label(bar, text="|", bg=BG, fg=LINE).pack(side="left", padx=14)
        self.srv_lbl = tk.Label(bar, text="Server: -", bg=BG, fg=INFO, font=(FONT, 10, "bold")); self.srv_lbl.pack(side="left")
        self.clock_lbl = tk.Label(bar, text="", bg=BG, fg=MUTED, font=(FONT, 10)); self.clock_lbl.pack(side="right", padx=16)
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

        _, top, af = card(f, "Account (for shared / multi-user relay)")
        self.email = tk.StringVar(value=self.core.st.get("email", "")); self.pw = tk.StringVar()
        af.columnconfigure(1, weight=1)
        tk.Label(af, text="email", bg=CARD, fg=MUTED, font=(FONT, 9)).grid(row=0, column=0, sticky="w", pady=3, padx=(0, 10))
        entry(af, self.email).grid(row=0, column=1, sticky="ew", pady=3, ipady=5)
        tk.Label(af, text="password", bg=CARD, fg=MUTED, font=(FONT, 9)).grid(row=1, column=0, sticky="w", pady=3, padx=(0, 10))
        entry(af, self.pw, show="•").grid(row=1, column=1, sticky="ew", pady=3, ipady=5)
        ar = tk.Frame(af, bg=CARD); ar.grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        flat_button(ar, "Sign in", self.sign_in, "primary").pack(side="left")
        flat_button(ar, "Sign out", self.sign_out).pack(side="left", padx=8)
        self.acct_lbl = tk.Label(ar, text="", bg=CARD, fg=OK, font=(FONT, 9)); self.acct_lbl.pack(side="left", padx=10)
        tk.Label(af, text="Needed only when the relay uses accounts (multi-user). The password goes straight to Supabase Auth; only a refresh token is stored.",
                 bg=CARD, fg=MUTED, font=(FONT, 9)).grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))

        _, top, pf = card(f, "Pairing")
        row = tk.Frame(pf, bg=CARD); row.pack(fill="x")
        flat_button(row, "+  Create pairing code", self.make_code, "primary").pack(side="left")
        flat_button(row, "Copy pairing text", self.copy_code).pack(side="left", padx=8)
        flat_button(row, "Unpair all", self.unpair).pack(side="left")
        self.code_lbl = tk.Label(row, text="", font=(MONO, 15, "bold"), bg=OK_BG, fg=OK, padx=14, pady=4, highlightthickness=1, highlightbackground=OK)
        self.code_lbl.pack(side="right")
        mid = tk.Frame(pf, bg=CARD); mid.pack(fill="x", pady=(12, 0))
        left = tk.Frame(mid, bg=CARD); left.pack(side="left", fill="both", expand=True)
        tk.Label(left, text="Pairing text. Make a NEW code for each device (controller or phone).", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w")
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
        side_b = tk.Frame(lf, bg=INPUT, highlightthickness=1, highlightbackground=LINE); side_b.pack(side="right", fill="y", padx=(10, 0))
        self.bear = tk.Canvas(side_b, width=170, height=170, bg=INPUT, highlightthickness=0); self.bear.pack(padx=8, pady=(8, 0))
        draw_bear(self.bear, 170)
        self.bear_lbl = tk.Label(side_b, text="● READY", bg=INPUT, fg=OK, font=(FONT, 10), wraplength=170); self.bear_lbl.pack(pady=(0, 8))
        self.log = scrolledtext.ScrolledText(lf, height=9, bg=INPUT, fg=LOGFG, font=(MONO, 10), relief="flat",
                                             highlightthickness=1, highlightbackground=LINE, insertbackground=FG, padx=8, pady=6)
        self.log.pack(fill="both", expand=True)
        for tag, col in (("info", INFO), ("cmd", WARN), ("ok", OK), ("bad", DANGER_H)):
            self.log.tag_config(tag, foreground=col)
        self.add_log(f"Assistant.AI agent {agent_core.VERSION}. Log file: {self.core.audit_file}")

    def _build_tasks(self, f):
        st = ttk.Style(self); st.theme_use("clam")
        st.configure("Treeview", background=INPUT, fieldbackground=INPUT, foreground=FG, rowheight=28, borderwidth=0, font=(FONT, 10))
        st.configure("Treeview.Heading", background=LINE, foreground=FG, relief="flat", font=(FONT, 10, "bold"))
        st.map("Treeview", background=[("selected", ACC_D)], foreground=[("selected", "#1a1714")])
        _, top, b = card(f, "Scheduled tasks")
        cols = (("name", "Name", 150), ("when", "When", 130), ("source", "From", 70), ("last", "Last run", 130), ("status", "Last result", 90), ("on", "On", 50))
        self.tree = ttk.Treeview(b, columns=[c[0] for c in cols], show="headings", height=7, selectmode="browse")
        for c, t, w in cols:
            self.tree.heading(c, text=t); self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="x"); self.tree.bind("<<TreeviewSelect>>", self.on_task_select)
        r = tk.Frame(b, bg=CARD); r.pack(fill="x", pady=(10, 0))
        flat_button(r, "Run now", lambda: self.task_act("run")).pack(side="left")
        flat_button(r, "Enable / Disable", lambda: self.task_act("toggle")).pack(side="left", padx=8)
        flat_button(r, "Delete", lambda: self.task_act("delete")).pack(side="left")
        tk.Label(r, text="Tasks run only while this app is open and remote control is not paused.", bg=CARD, fg=MUTED,
                 font=(FONT, 9)).pack(side="right")
        self.edit_id = None
        _, top2, e = card(f, "Add / edit task")
        self.t_title = top2
        self.t_name = tk.StringVar(); self.t_kind = tk.StringVar(value="Daily at (HH:MM)"); self.t_when = tk.StringVar(value="09:00")
        e.columnconfigure(1, weight=1)
        tk.Label(e, text="Name", bg=CARD, fg=MUTED, font=(FONT, 9)).grid(row=0, column=0, sticky="w", pady=3, padx=(0, 10))
        entry(e, self.t_name).grid(row=0, column=1, columnspan=2, sticky="ew", pady=3, ipady=4)
        tk.Label(e, text="Repeat", bg=CARD, fg=MUTED, font=(FONT, 9)).grid(row=1, column=0, sticky="w", pady=3)
        om = tk.OptionMenu(e, self.t_kind, "Daily at (HH:MM)", "Every N minutes")
        om.config(bg=LINE, fg=FG, activebackground=HOVER, activeforeground=FG, relief="flat", highlightthickness=0, font=(FONT, 10))
        om["menu"].config(bg=INPUT, fg=FG, font=(FONT, 10))
        om.grid(row=1, column=1, sticky="w", pady=3)
        entry(e, self.t_when).grid(row=1, column=2, sticky="w", pady=3, ipady=4, padx=(8, 0))
        tk.Label(e, text="PowerShell command", bg=CARD, fg=MUTED, font=(FONT, 9)).grid(row=2, column=0, sticky="nw", pady=3)
        self.t_cmd = tk.Text(e, height=3, bg=INPUT, fg=FG, insertbackground=FG, relief="flat", font=(MONO, 10),
                             highlightthickness=1, highlightbackground=LINE, highlightcolor=ACC)
        self.t_cmd.grid(row=2, column=1, columnspan=2, sticky="ew", pady=3)
        rr = tk.Frame(e, bg=CARD); rr.grid(row=3, column=1, sticky="w", pady=(6, 0))
        flat_button(rr, "Save task", self.task_save, "primary").pack(side="left")
        flat_button(rr, "New task", self.task_clear).pack(side="left", padx=8)
        self.refresh_tasks()

    def refresh_tasks(self):
        if not hasattr(self, "tree"): return
        sel = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for t in self.core.tasks:
            lr = time.strftime("%m-%d %H:%M", time.localtime(t["last_run"])) if t.get("last_status", "-") != "-" else "-"
            self.tree.insert("", "end", iid=t["id"], values=(t["name"], self.core.task_when(t), t.get("source", "local"), lr,
                                                             t.get("last_status", "-"), "yes" if t.get("enabled") else "no"))
        if sel and self.tree.exists(sel[0]): self.tree.selection_set(sel[0])

    def refresh_controllers(self):
        if not hasattr(self, "ctree"): return
        sel = self.ctree.selection()
        self.ctree.delete(*self.ctree.get_children())
        for c in self.core.controllers():
            self.ctree.insert("", "end", iid=c["sid"], values=(c.get("ctl_name", "?"), c.get("kind", "cli"), c.get("since", ""),
                                                                c.get("fp", ""), "ON" if c.get("ask") else "off"))
        if sel and self.ctree.exists(sel[0]): self.ctree.selection_set(sel[0])

    def _sel_ctl(self):
        sel = self.ctree.selection()
        if not sel:
            messagebox.showinfo("Assistant.AI", "اختار جهاز من الجدول الأول.")
            return None
        return self.core.get_controller(sel[0])

    def ctl_toggle_ask(self):
        c = self._sel_ctl()
        if c: self.core.set_controller_ask(c["sid"], not c.get("ask"))

    def ctl_revoke(self):
        c = self._sel_ctl()
        if c and messagebox.askyesno("Assistant.AI", f"تشيل صلاحية '{c.get('ctl_name')}'؟"):
            self.core.revoke(c["sid"])

    def on_task_select(self, _e=None):
        sel = self.tree.selection()
        t = self.core.get_task(sel[0]) if sel else None
        if not t: return
        self.edit_id = t["id"]; self.t_name.set(t["name"])
        self.t_kind.set("Daily at (HH:MM)" if t["kind"] == "daily" else "Every N minutes")
        self.t_when.set(t.get("time") if t["kind"] == "daily" else str(t.get("minutes")))
        self.t_cmd.delete("1.0", "end"); self.t_cmd.insert("end", t["cmd"])

    def task_clear(self):
        self.edit_id = None; self.t_name.set(""); self.t_when.set("09:00"); self.t_kind.set("Daily at (HH:MM)")
        self.t_cmd.delete("1.0", "end"); self.tree.selection_remove(self.tree.selection())

    def task_save(self):
        kind = "daily" if self.t_kind.get().startswith("Daily") else "interval"
        try:
            if self.edit_id:
                self.core.update_task(self.edit_id, self.t_name.get(), self.t_cmd.get("1.0", "end"), kind, self.t_when.get().strip())
            else:
                self.core.add_task(self.t_name.get(), self.t_cmd.get("1.0", "end"), kind, self.t_when.get().strip(), "local")
            self.task_clear()
        except ValueError as e:
            messagebox.showerror("Assistant.AI", str(e))

    def task_act(self, act):
        sel = self.tree.selection()
        if not sel:
            return messagebox.showinfo("Assistant.AI", "اختار مهمة من الجدول الأول.")
        t = self.core.get_task(sel[0])
        if not t: return
        if act == "run": self.core.run_task_now(t["id"])
        elif act == "toggle": self.core.set_task_enabled(t["id"], not t.get("enabled"))
        elif act == "delete" and messagebox.askyesno("Assistant.AI", f"تمسح المهمة '{t['name']}'؟"):
            self.core.delete_task(t["id"]); self.task_clear()

    def _build_settings(self, f):
        _, _, cb = card(f, "Paired controllers (each has its own keys)")
        cols = (("name", "Device", 190), ("kind", "Type", 70), ("since", "Paired", 120), ("fp", "Fingerprint", 170), ("ask", "Ask each cmd", 100))
        self.ctree = ttk.Treeview(cb, columns=[c[0] for c in cols], show="headings", height=4, selectmode="browse")
        for c, t, w in cols:
            self.ctree.heading(c, text=t); self.ctree.column(c, width=w, anchor="w")
        self.ctree.pack(fill="x")
        cr = tk.Frame(cb, bg=CARD); cr.pack(fill="x", pady=(10, 0))
        flat_button(cr, "Toggle ask before each command", self.ctl_toggle_ask).pack(side="left")
        flat_button(cr, "Revoke selected", self.ctl_revoke, "danger").pack(side="left", padx=8)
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
        self.file_log = scrolledtext.ScrolledText(b, bg=INPUT, fg=LOGFG, font=(MONO, 10), relief="flat",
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
               "- Several controllers (your assistant, your phone) can be paired; each has its own keys and can be revoked\n"
               "  separately in Settings. New devices ask before every command by default.\n"
               "- A paired controller can also fetch a file (max 15 MB) and add scheduled tasks; both are logged,\n"
               "  and both ask you first when 'Ask before each command' is on.\n"
               "- The app posts events (started, command finished, low battery...) to the paired controller.\n"
               "- The agent never starts by itself and stops when you close this window.")
        tk.Label(b, text=txt, bg=CARD, fg=FG, font=(FONT, 11), justify="left").pack(anchor="w")

    # ---------- helpers ----------
    def show_page(self, name):
        self.page = name
        for n, p in self.pages.items():
            p.pack_forget()
        self.pages[name].pack(fill="both", expand=True)
        for n, l in self.nav.items():
            l.config(bg=HOVER if n == name else SIDE, fg=ACC if n == name else MUTED)
            self.navbar[n].config(bg=ACC if n == name else SIDE)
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
        if hasattr(self, "bear_lbl"):
            if "status=done" in line: self.bear_lbl.config(text="● SUCCESS " + line.split("status=", 1)[1][:34], fg=OK)
            elif tag == "bad": self.bear_lbl.config(text="● " + line[:40], fg=DANGER_H)
            elif tag == "cmd": self.bear_lbl.config(text="● RUNNING...", fg=WARN)
        if self.auto_var.get() if hasattr(self, "auto_var") else True:
            self.log.see("end")

    def refresh_status(self):
        if hasattr(self, "acct_lbl"):
            em = self.core.st.get("email", "")
            self.acct_lbl.config(text=("signed in: " + em) if self.core.st.get("uid") else (em + " (signed out)" if em else "not signed in"),
                                 fg=OK if self.core.st.get("uid") else MUTED)
        t = self.core.status_text()
        paused = "PAUSED" in t
        self.pill.config(text=("● " + t) if True else t, bg="#33280f" if paused else (OK_BG if "Paired" in t else LINE),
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

    def sign_in(self):
        if not self.core.configured():
            return messagebox.showwarning("Assistant.AI", "احفظ بيانات الـ Relay الأول (اضغط Test Connection).")
        try:
            em = self.core.sign_in(self.email.get(), self.pw.get())
            self.pw.set("")
            messagebox.showinfo("Assistant.AI", f"تم تسجيل الدخول ✅\n{em}")
        except Exception as e:
            messagebox.showerror("Assistant.AI", f"تسجيل الدخول فشل:\n{e}")
        self.refresh_status()

    def sign_out(self):
        self.core.sign_out(); self.refresh_status()

    def make_code(self):
        if not self.core.configured():
            return messagebox.showwarning("Assistant.AI", "احفظ بيانات الـ Relay الأول (اضغط Test Connection).")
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

    def pair_dialog(self, name, sas):
        """Modal Allow/Deny window. Returns (allowed, ask_before_each_command)."""
        dlg = tk.Toplevel(self); dlg.title("طلب ربط جديد"); dlg.configure(bg=CARD); dlg.transient(self)
        dlg.resizable(False, False)
        res = {"ok": False}
        tk.Label(dlg, text=f"الجهاز '{name}' عايز يتحكم في الكمبيوتر ده", bg=CARD, fg=FG, font=(FONT, 12, "bold"),
                 padx=24, pady=14).pack()
        tk.Label(dlg, text=sas, bg=CARD, fg=OK, font=(MONO, 34, "bold")).pack(pady=(0, 4))
        tk.Label(dlg, text="رقم التحقق: اسمح بس لو نفس الرقم ظاهر عند الجهاز التاني.", bg=CARD, fg=MUTED,
                 font=(FONT, 10), padx=24).pack()
        ask = tk.BooleanVar(value=True)
        tk.Checkbutton(dlg, text="اسألني قبل كل أمر من الجهاز ده (موصى بيه)", variable=ask, bg=CARD, fg=FG, selectcolor=INPUT,
                       activebackground=CARD, activeforeground=FG, font=(FONT, 10), bd=0, highlightthickness=0).pack(pady=12)
        row = tk.Frame(dlg, bg=CARD); row.pack(pady=(0, 16))
        def done(v): res["ok"] = v; dlg.destroy()
        flat_button(row, "Allow", lambda: done(True), "primary").pack(side="left", padx=8)
        flat_button(row, "Deny", lambda: done(False), "danger").pack(side="left", padx=8)
        dlg.protocol("WM_DELETE_WINDOW", lambda: done(False))
        dlg.update_idletasks()
        dlg.geometry("+%d+%d" % (self.winfo_rootx() + 200, self.winfo_rooty() + 150))
        dlg.grab_set(); dlg.lift(); dlg.focus_force()
        self.wait_window(dlg)
        return (res["ok"], bool(ask.get()))

    def copy_code(self):
        if self._code:
            self.clip(self._code)

    def unpair(self):
        if messagebox.askyesno("Assistant.AI", "تشيل صلاحية كل الأجهزة المتوصلة؟"):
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
                    self.refresh_status(); self.refresh_controllers()
                elif m[0] == "tasks":
                    self.refresh_tasks()
                elif m[0] == "live":
                    self.live_banner(m[1])
                elif m[0] == "power":
                    self.power_banner(m[1])
                elif m[0] == "study":
                    self.study_notice(m[1])
                elif m[0] == "ask_pair":
                    name, sas = m[1]
                    m[3]["ok"] = self.pair_dialog(name, sas)
                    m[2].set()
                elif m[0] == "ask_cmd":
                    m[3]["ok"] = messagebox.askyesno("أمر جديد", "الأمر ده عايز يتنفذ على جهازك:\n\n" + m[1][0][:1500] + "\n\nتسمح؟")
                    m[2].set()
        except queue.Empty:
            pass
        self.refresh_status()
        self.after(200, self.poll)

    # ----- remote control indicator (always on top) -----
    def _top_window(self, name, bg, y):
        w = getattr(self, name, None)
        if w is not None:
            try:
                if w.winfo_exists(): return w
            except Exception: pass
        w = tk.Toplevel(self); w.overrideredirect(True); w.attributes("-topmost", True); w.configure(bg=bg)
        setattr(self, name, w); return w

    def _place_top(self, w, y):
        w.update_idletasks()
        W = w.winfo_reqwidth(); sw = self.winfo_screenwidth()
        w.geometry("+%d+%d" % (max(0, (sw - W) // 2), y)); w.lift()

    def live_banner(self, d):
        try:
            if not d.get("active"):
                w = getattr(self, "_live_win", None)
                if w is not None:
                    try: w.destroy()
                    except Exception: pass
                    self._live_win = None
                return
            names = ", ".join(sorted({x["who"] for x in d["sessions"]}))
            ctl = any(x["mode"] == "control" for x in d["sessions"])
            txt = ("🔴 " + names + (" بيتحكم في الجهاز ده" if ctl else " بيشوف الشاشة دلوقتي"))
            w = self._top_window("_live_win", "#7a1f1a", 0)
            if not getattr(w, "_built", False):
                w._lbl = tk.Label(w, text=txt, bg="#7a1f1a", fg="#ffffff", font=("Segoe UI", 12, "bold"), padx=14, pady=6)
                w._lbl.pack(side="left")
                b = tk.Button(w, text="⛔ STOP", bg="#ffffff", fg="#7a1f1a", font=("Segoe UI", 11, "bold"), bd=0, padx=14, pady=4,
                              cursor="hand2", command=self.core.emergency_stop)
                b.pack(side="left", padx=8, pady=4); w._built = True
            else:
                w._lbl.config(text=txt)
            self._place_top(w, 0)
        except Exception as e:
            self.add_log("Live banner error: %s" % e)

    def study_notice(self, d):
        try:
            w = tk.Toplevel(self); w.overrideredirect(True); w.attributes("-topmost", True); w.configure(bg="#2a2520", highlightthickness=1, highlightbackground=ACC)
            tk.Label(w, text="⏰ %s%s\nالميعاد: %s (باقي %d ساعة أو أقل)" % (d["title"], (" · " + d["course"]) if d.get("course") else "", d["due"], d["hours"]),
                     bg="#2a2520", fg=FG, font=("Segoe UI", 11), justify="right", padx=14, pady=10).pack(side="left")
            tk.Button(w, text="تمام", bg=ACC, fg="#1a1714", bd=0, padx=12, command=w.destroy).pack(side="left", padx=8)
            w.update_idletasks(); w.geometry("+%d+%d" % (self.winfo_screenwidth() - w.winfo_reqwidth() - 20, 80)); self.after(30000, lambda: w.winfo_exists() and w.destroy())
        except Exception as e:
            self.add_log("Study notice error: %s" % e)

    def power_banner(self, d):
        try:
            w = getattr(self, "_pow_win", None)
            if d.get("op") not in ("restart", "shutdown"):
                if w is not None:
                    try: w.destroy()
                    except Exception: pass
                    self._pow_win = None
                return
            if w is not None:
                try: w.destroy()
                except Exception: pass
            w = self._top_window("_pow_win", "#8a5a00", 0); self._pow_win = w
            self._pow_end = d.get("at", time.time() + 30); self._pow_op = "إعادة التشغيل" if d["op"] == "restart" else "الإيقاف"
            w._lbl = tk.Label(w, text="", bg="#8a5a00", fg="#ffffff", font=("Segoe UI", 13, "bold"), padx=14, pady=8); w._lbl.pack(side="left")
            tk.Button(w, text="إلغاء", bg="#ffffff", fg="#8a5a00", font=("Segoe UI", 11, "bold"), bd=0, padx=14, pady=4, cursor="hand2",
                      command=self.core.power_cancel_local).pack(side="left", padx=8, pady=4)
            self._pow_tick()
        except Exception as e:
            self.add_log("Power banner error: %s" % e)

    def _pow_tick(self):
        w = getattr(self, "_pow_win", None)
        if w is None: return
        try:
            left = int(self._pow_end - time.time())
            if left < -5: w.destroy(); self._pow_win = None; return
            w._lbl.config(text="⏳ %s بعد %d ثانية" % (self._pow_op, max(0, left))); self._place_top(w, 40)
            self.after(500, self._pow_tick)
        except Exception: pass

    def on_close(self):
        if messagebox.askyesno("Assistant.AI", "لو قفلت البرنامج التحكم عن بعد هيقف. تقفل؟"):
            self.core.quit(); self.destroy()


if __name__ == "__main__":
    App().mainloop()
