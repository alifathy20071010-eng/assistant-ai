#!/usr/bin/env python3
"""Assistant.AI controller. Needs: Python 3 + cryptography. relay.py must sit next to this file or one folder up.

  assistant_ctl.py signin <email> [--password X | env AAI_CTL_PASSWORD | hidden prompt] [--url U --key K]
                                                             sign in for multi-user relays (session cached in auth.json, password never stored)
  assistant_ctl.py signout                                   forget the cached session
  assistant_ctl.py pair <PAIRING_STRING> [--name ali-pc]   pair with a PC (PC user must press Allow)
  assistant_ctl.py list                                    paired PCs and whether they are online
  assistant_ctl.py info <name>                             hostname, user, OS of the PC
  assistant_ctl.py run <name> "<powershell command>" [--timeout 120] [--cwd C:\\path] [--json]
  assistant_ctl.py ping <name>
  assistant_ctl.py getfile <name> "<remote path>" [--out local_path] [--timeout 300]   download a file (max 15 MB)
  assistant_ctl.py put <name> <local file>                 upload a file to the PC (saved in Downloads\\Phone, max 15 MB)
  assistant_ctl.py ls <name> [folder]                      list a folder on the PC (no folder = drives and common folders)
  assistant_ctl.py screenshot <name> [--out file.jpg]       screenshot of the PC screen (JPEG)
  assistant_ctl.py watch [name...] [--offline-after 90]    notification feed (JSON lines: events + online/offline changes)
  assistant_ctl.py schedule <name> add --task-name N --cmd "..." (--daily HH:MM | --every MINUTES)
  assistant_ctl.py schedule <name> list | remove ID | enable ID | disable ID | run ID
  assistant_ctl.py click <name> X Y [--button right] [--double]     click at pixel X,Y of the LAST screenshot (or --ref WxH, or --norm with 0..1)
  assistant_ctl.py move|drag|scroll|type|key ...                     move X Y | drag X1 Y1 X2 Y2 | scroll NOTCHES [--dx N] | type "text" [--enter] | key ctrl+c [alt+tab ...]
  assistant_ctl.py session <name> start|stop                         control session (approved once on the PC, ends after 2 min idle)
  assistant_ctl.py power <name> lock|sleep|restart|shutdown|cancel [--yes]   restart/shutdown need --yes and wait 30 s on the PC
  assistant_ctl.py wake <mac> [--broadcast 192.168.1.255]            Wake-on-LAN magic packet (only works on the PC's own network)
  assistant_ctl.py site <name> add --url URL [--site-name N] [--interval MIN] [--keyword K] [--login basic|form|cookie --user U --login-url URL]
        passwords/cookies are read from env ASSISTANT_SITE_PASSWORD / ASSISTANT_SITE_COOKIE (or a hidden prompt), never from the command line
  assistant_ctl.py site <name> list | remove ID | check ID | enable ID | disable ID
  assistant_ctl.py events <name> [--wait SECONDS] [--peek]   print new PC events as JSON lines (cursor is remembered)
  assistant_ctl.py stop <name>                             emergency stop (kills running commands, pauses PC)
  assistant_ctl.py unpair <name>                           forget this PC locally
Config dir: env ASSISTANT_CTL_HOME or ~/.assistant_ctl
"""
import os, sys, json, time, socket, argparse, uuid, base64, getpass
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import relay as R


def home() -> Path:
    p = Path(os.environ.get("ASSISTANT_CTL_HOME") or (Path.home() / ".assistant_ctl")); p.mkdir(parents=True, exist_ok=True)
    try: os.chmod(p, 0o700)
    except Exception: pass
    return p


def load():
    try: return json.loads((home() / "devices.json").read_text())
    except Exception: return {}


def save(d):
    f = home() / "devices.json"
    f.write_text(json.dumps(d, indent=1))
    try: os.chmod(f, 0o600)
    except Exception: pass


def get_dev(name):
    d = load()
    if name not in d:
        sys.exit(f"Unknown device '{name}'. Known: {', '.join(d) or '(none)'}")
    return d, d[name]


def auth_path():
    return home() / "auth.json"


def load_auth():
    try: return json.loads(auth_path().read_text())
    except Exception: return {}


def save_auth(a):
    f = auth_path()
    f.write_text(json.dumps(a, indent=1))
    try: os.chmod(f, 0o600)
    except Exception: pass


def attach_auth(rl, url):
    """Give the relay the cached account session (if it matches this project) and persist token refreshes."""
    a = load_auth()
    if a.get("url") == url.rstrip("/") and a.get("refresh_token"):
        rl.access_token = a.get("access_token", "")
        rl.refresh_token = a.get("refresh_token", "")
        rl.token_exp = float(a.get("token_exp", 0) or 0)
        rl.uid = a.get("uid", "")
        def _save(at, rt, exp, uid):
            save_auth({"url": rl.url, "email": a.get("email", ""), "access_token": at,
                       "refresh_token": rt, "token_exp": exp, "uid": uid})
        rl.on_token = _save


def relay_of(dev):
    rl = R.Relay(dev["url"], dev["key"])
    attach_auth(rl, dev["url"])
    return rl


def cmd_signin(a):
    url, key = a.url or os.environ.get("AAI_RELAY_URL", ""), a.key or os.environ.get("AAI_RELAY_KEY", "")
    if not (url and key):
        d = load()
        if d:
            dev = next(iter(d.values()))
            url, key = url or dev["url"], key or dev["key"]
    if not (url and key):
        sys.exit("Give --url/--key, set AAI_RELAY_URL/AAI_RELAY_KEY, or pair a device first.")
    pw = a.password or os.environ.get("AAI_CTL_PASSWORD") or getpass.getpass("Password: ")
    rl = R.Relay(url, key)
    try:
        rl.sign_in(a.email, pw)
    except Exception as e:
        sys.exit(f"Sign-in failed: {e}")
    save_auth({"url": rl.url, "email": a.email.strip(), "access_token": rl.access_token,
               "refresh_token": rl.refresh_token, "token_exp": rl.token_exp, "uid": rl.uid})
    print(f"SIGNED IN as {a.email.strip()} (uid {rl.uid}). Password NOT stored; session cached in {auth_path()}.")


def cmd_signout(a):
    try: auth_path().unlink()
    except FileNotFoundError: pass
    print("Signed out (cached session removed).")


def send(dev, obj):
    d = dict(obj)
    dev["last_seq"] = max(int(time.time() * 1000), dev.get("last_seq", 0) + 1)
    d["seq"] = dev["last_seq"]; d["ts"] = time.time()
    relay_of(dev).send(dev["sid"], "c", R.seal(dev["k_c2p"], d, dev["sid"] + "c"))


def read_rows(dev, rows):
    out = []
    for r in rows:
        try: out.append((r["id"], R.unseal(dev["k_p2c"], r["payload"], dev["sid"] + "p")))
        except Exception: pass
    return out


def wait_for(dev, want_type, req_id, timeout, poll=1.0):
    rl = relay_of(dev)
    rows0 = rl.fetch(dev["sid"], 0, not_sender="c", limit=1, desc=True)
    last = rows0[0]["id"] if rows0 else 0      # only look at replies newer than now
    # send happens before this call is made by callers, so re-scan a short window back
    last = max(0, last - 50)
    end = time.time() + timeout
    while time.time() < end:
        for rid, m in read_rows(dev, rl.fetch(dev["sid"], last, not_sender="c")):
            last = max(last, rid)
            if m.get("type") in ((want_type,) if isinstance(want_type, str) else want_type) and m.get("id") == req_id:
                return m
        time.sleep(poll)
    return None


def request(name, obj, want, timeout, poll=1.0):
    d, dev = get_dev(name)
    obj["id"] = uuid.uuid4().hex[:12]
    send(dev, obj); save(d)
    return wait_for(dev, want, obj["id"], timeout, poll)


def cmd_pair(a):
    p = R.parse_pairing_string(a.string)
    rl = R.Relay(p["u"], p["k"])
    attach_auth(rl, p["u"])
    sk, pk = R.gen_keypair()
    ch = R.pair_channel(p["c"])
    name = a.name or p.get("d") or "pc"
    rows = rl.fetch(ch, 0, limit=1, desc=True)
    last = rows[0]["id"] if rows else 0
    rl.send(ch, "c", json.dumps({"t": "pair_req", "pk": R.b64e(pk), "mac": R.b64e(R.pair_mac(p["c"], pk)),
                                 "name": a.ctl_name or ("controller@" + socket.gethostname())}))
    print(f"Pairing request sent to '{p.get('d','PC')}'.")
    print(f"VERIFICATION NUMBER: {R.sas(p['pk_bytes'], pk)}")
    print("Tell the PC user to press Allow only if their screen shows the SAME number.", flush=True)
    end = time.time() + a.timeout
    while time.time() < end:
        for r in rl.fetch(ch, last, not_sender="c"):
            last = max(last, r["id"])
            try: m = json.loads(r["payload"])
            except Exception: continue
            if m.get("t") == "pair_denied":
                sys.exit("The PC user DENIED the pairing.")
            if m.get("t") == "pair_ok":
                sess = R.derive_session(R.dh(sk, p["pk_bytes"]), p["c"])
                try: ok = R.unseal(sess["k_p2c"], m["enc"], sess["sid"] + "p")
                except Exception: sys.exit("Pairing reply failed authentication. Aborted.")
                d = load()
                d[name] = dict(sess, url=p["u"], key=p["k"], pc_pk=R.b64e(p["pk_bytes"]), device=ok.get("device"),
                               fp=R.fingerprint(p["pk_bytes"]), last_seq=0, paired_at=time.strftime("%Y-%m-%d %H:%M"))
                save(d)
                print(f"PAIRED as '{name}' (PC: {ok.get('device')}, fingerprint {d[name]['fp']})")
                return 0
        time.sleep(2)
    sys.exit("Timed out waiting for the PC user to press Allow.")


def cmd_list(a):
    d = load()
    if not d: print("(no paired devices)"); return 0
    for name, dev in d.items():
        status = "unknown"
        try:
            rows = relay_of(dev).fetch(dev["sid"] + "h", 0, not_sender="c", limit=5, desc=True)
            for _, m in read_rows(dev, rows):
                if m.get("type") == "heartbeat":
                    age = int(time.time() - m.get("ts", 0))
                    status = ("ONLINE" if age < 60 else "offline") + f" (last seen {age}s ago)" + (", PAUSED" if m.get("paused") else "")
                    break
            else: status = "no recent signal (offline?)"
        except Exception as e: status = f"relay error: {e}"
        print(f"{name}\t{dev.get('device')}\tfp={dev.get('fp')}\t{status}")
    return 0


def cmd_info(a):
    m = request(a.name, {"type": "info"}, "info", a.timeout)
    if not m: sys.exit("No reply (PC offline, paused or agent closed).")
    print(json.dumps(m["info"], indent=1, ensure_ascii=False)); return 0


def cmd_ping(a):
    t = time.time(); m = request(a.name, {"type": "ping"}, "pong", a.timeout)
    if not m: sys.exit("No reply.")
    print(f"pong {time.time()-t:.1f}s"); return 0


def cmd_stop(a):
    m = request(a.name, {"type": "stop"}, "stopped", a.timeout)
    print("stopped" if m else "No confirmation (PC may be offline)"); return 0 if m else 1


def cmd_run(a):
    m = request(a.name, {"type": "run", "cmd": a.command, "timeout": a.timeout, "cwd": a.cwd}, "result", a.timeout + 20)
    if not m: sys.exit("No reply (PC offline, paused, or the user has not approved the command yet).")
    if a.json:
        print(json.dumps({k: m.get(k) for k in ("status", "exit", "stdout", "stderr", "duration")}, ensure_ascii=False))
    else:
        if m.get("stdout"): sys.stdout.write(m["stdout"])
        if m.get("stderr"): sys.stderr.write(m["stderr"])
        print(f"\n[status={m.get('status')} exit={m.get('exit')} {m.get('duration','?')}s]")
    return m.get("exit") if isinstance(m.get("exit"), int) and 0 <= m["exit"] < 256 else 1



def cmd_getfile(a):
    d, dev = get_dev(a.name)
    rl = relay_of(dev)
    rows0 = rl.fetch(dev["sid"] + "f", 0, not_sender="c", limit=1, desc=True)
    fcur = rows0[0]["id"] if rows0 else 0
    rid = uuid.uuid4().hex[:12]
    send(dev, ({"type": "screenshot", "id": rid} if getattr(a, "shot", False) else {"type": "getfile", "id": rid, "path": a.path})); save(d)
    meta = None; last = max(0, relay_last(dev) - 50); end = time.time() + a.timeout
    while time.time() < end and not meta:
        for rid2, m in read_rows(dev, rl.fetch(dev["sid"], last, not_sender="c")):
            last = max(last, rid2)
            if m.get("id") == rid and m.get("type") == "file_error":
                sys.exit("PC says: " + m.get("error", "error"))
            if m.get("id") == rid and m.get("type") == "file_meta":
                meta = m
        if not meta: time.sleep(1)
    if not meta: sys.exit("No reply (PC offline, paused, or waiting for the user to approve).")
    print(f"receiving {meta['name']} ({meta['size']} bytes, {meta['chunks']} chunks)...", file=sys.stderr)
    got = {}
    while time.time() < end and len(got) < meta["chunks"]:
        for rid2, m in read_rows(dev, rl.fetch(dev["sid"] + "f", fcur, not_sender="c", limit=8)):
            fcur = max(fcur, rid2)
            if m.get("id") == rid and m.get("type") == "file_chunk":
                got[m["i"]] = base64.b64decode(m["d"])
        if len(got) < meta["chunks"]:
            for _, m in read_rows(dev, rl.fetch(dev["sid"], last, not_sender="c")):
                if m.get("id") == rid and m.get("type") == "file_error":
                    sys.exit("PC aborted: " + m.get("error", ""))
            time.sleep(1)
    if len(got) < meta["chunks"]: sys.exit(f"Timed out: got {len(got)}/{meta['chunks']} chunks.")
    data = b"".join(got[i] for i in range(meta["chunks"]))
    import hashlib
    if hashlib.sha256(data).hexdigest() != meta["sha256"] or len(data) != meta["size"]:
        sys.exit("Checksum mismatch: file corrupted in transit. Not saved.")
    out = a.out or os.path.join(os.getcwd(), os.path.basename(meta["name"]))
    if os.path.isdir(out): out = os.path.join(out, meta["name"])
    open(out, "wb").write(data)
    print(f"saved {out} ({len(data)} bytes, sha256 ok)"); return 0


def relay_last(dev):
    rows = relay_of(dev).fetch(dev["sid"], 0, not_sender="c", limit=1, desc=True)
    return rows[0]["id"] if rows else 0


def cmd_site(a):
    if a.action == "add":
        if not a.url: sys.exit("--url is required")
        req = {"type": "site_add", "name": a.site_name or "", "url": a.url, "interval": a.interval, "keyword": a.keyword or ""}
        if a.login:
            lg = {"kind": a.login}
            if a.login == "cookie":
                lg["cookie"] = os.environ.get("ASSISTANT_SITE_COOKIE") or __import__("getpass").getpass("Cookie header: ")
            else:
                lg["user"] = a.user or ""
                lg["password"] = os.environ.get("ASSISTANT_SITE_PASSWORD") or __import__("getpass").getpass("Site password: ")
                if a.login == "form":
                    lg["login_url"] = a.login_url or a.url
                    if a.user_field: lg["user_field"] = a.user_field
                    if a.pass_field: lg["pass_field"] = a.pass_field
            req["login"] = lg
    elif a.action == "list":
        req = {"type": "site_list"}
    else:
        if not a.arg: sys.exit("site id required")
        req = {"type": "site_" + a.action, "site_id": a.arg}
    m = request(a.name, req, "site_reply", a.timeout)
    if not m: sys.exit("No reply (PC offline, paused, or waiting for user approval).")
    if not m.get("ok"): sys.exit("Failed: " + m.get("msg", ""))
    if a.action == "list":
        for t in m.get("sites", []):
            print(f"{t['id']}\t{'on ' if t['enabled'] else 'off'}\tevery {t['interval']}m\t{t['status']}\t{'login' if t['has_login'] else 'open'}\t{t['name']}\t{t['url']}\t{t.get('error','')}")
        if not m.get("sites"): print("(no sites)")
    else:
        print(m.get("msg"), (m.get("site") or {}).get("id", ""), json.dumps(m.get("result")) if m.get("result") else "")
    return 0


# ---- live control: click / move / drag / scroll / type / key / power ----
def _need_session(name, timeout):
    m = request(name, {"type": "live_start", "mode": "control", "stream": False}, ("live_ready", "live_error"), timeout, 0.4)
    if not m: sys.exit("No reply (PC offline, paused, or waiting for approval on the PC screen).")
    if m["type"] == "live_error": sys.exit("Failed: " + m.get("error", ""))
    return m


def _pt(a, x, y):
    """Coordinates are pixels of the LAST screenshot the PC sent to this controller, unless --ref WxH or --norm is given."""
    if a.norm: return {"nx": float(x), "ny": float(y)}
    o = {"x": float(x), "y": float(y)}
    if a.ref:
        try: w, h = a.ref.lower().split("x"); o["ref"] = [float(w), float(h)]
        except ValueError: sys.exit("--ref must look like 1920x1080")
    return o


def _do_ops(a, ops):
    _need_session(a.name, a.timeout)
    m = request(a.name, {"type": "input", "ops": ops}, ("input_ok", "input_error"), a.timeout, 0.4)
    if not m: sys.exit("No reply from the PC.")
    if m["type"] == "input_error": sys.exit("Failed: " + m.get("error", ""))
    print("ok", m.get("n"), "ops")
    return 0


def cmd_click(a):
    return _do_ops(a, [dict(k="click", b=a.button, n=2 if a.double else 1, **_pt(a, a.x, a.y))])


def cmd_move(a):
    return _do_ops(a, [dict(k="move", **_pt(a, a.x, a.y))])


def cmd_drag(a):
    x1, y1, x2, y2 = float(a.x1), float(a.y1), float(a.x2), float(a.y2)
    ops = [dict(k="move", **_pt(a, x1, y1)), dict(k="down", b=a.button)]
    steps = 10
    for i in range(1, steps + 1):
        ops.append(dict(k="move", **_pt(a, x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps)))
    ops.append(dict(k="up", b=a.button))
    return _do_ops(a, ops)


def cmd_scroll(a):
    ops = []
    if a.x is not None and a.y is not None: ops.append(dict(k="move", **_pt(a, a.x, a.y)))
    ops.append(dict(k="scroll", dy=int(a.dy) * 120, dx=int(a.dx) * 120))
    return _do_ops(a, ops)


def cmd_type(a):
    ops = [dict(k="text", s=a.text)]
    if a.enter: ops.append(dict(k="key", c="enter"))
    return _do_ops(a, ops)


def cmd_key(a):
    return _do_ops(a, [dict(k="key", c=c) for c in a.combos])


def cmd_session(a):
    if a.action == "stop":
        m = request(a.name, {"type": "live_stop"}, "live_stopped", a.timeout)
        print("stopped" if m else "No reply."); return 0
    m = _need_session(a.name, a.timeout); print(json.dumps(m)); return 0


def cmd_power(a):
    if a.op in ("restart", "shutdown") and not a.yes: sys.exit(f"'{a.op}' needs --yes (the PC waits 30 seconds, and 'power {a.name} cancel' aborts it).")
    m = request(a.name, {"type": "power", "op": a.op, "confirm": bool(a.yes)}, "power_reply", a.timeout, 0.5)
    if not m: sys.exit("No reply (PC offline, paused, or waiting for approval on the PC screen).")
    if not m.get("ok"): sys.exit("Failed: " + m.get("msg", ""))
    print(m.get("msg")); return 0


def cmd_agent(a):
    """assistant_ctl agent NAME --catalog | --plan '[{"a":"study","do":"list"}]' | --plan-file plan.json | STEP like study.list key=value ..."""
    if a.catalog: obj = {"type": "agent", "catalog": True}
    elif a.plan or a.plan_file:
        try: plan = json.loads(a.plan if a.plan else open(a.plan_file, encoding="utf-8").read())
        except Exception as e: sys.exit(f"Bad plan JSON: {e}")
        obj = {"type": "agent", "plan": plan}
    elif a.step:
        if "." not in a.step: sys.exit("Step must look like agent.action, e.g. study.list")
        ag, do = a.step.split(".", 1); st = {"a": ag, "do": do}
        for kv in a.args:
            if "=" not in kv: sys.exit(f"Bad argument '{kv}', use key=value")
            k, v = kv.split("=", 1)
            try: v = json.loads(v)
            except Exception: pass
            st[k] = v
        obj = {"type": "agent", "plan": [st]}
    else: sys.exit("Give --catalog, --plan, --plan-file or a step like study.list")
    m = request(a.name, obj, "agent_reply", a.timeout, 0.5)
    if not m: sys.exit("No reply (PC offline, paused, or waiting for approval on the PC screen).")
    print(json.dumps(m, ensure_ascii=False, indent=1))
    return 0 if m.get("ok") else 1


def cmd_wake(a):
    mac = a.mac.replace("-", ":").lower()
    raw = bytes.fromhex(mac.replace(":", ""))
    if len(raw) != 6: sys.exit("MAC must look like aa:bb:cc:dd:ee:ff")
    pkt = b"\xff" * 6 + raw * 16
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    for addr in (a.broadcast, "255.255.255.255"):
        for port in (9, 7): s.sendto(pkt, (addr, port))
    print("magic packet sent from THIS machine. It only works if this machine is on the same network as the PC.")
    return 0


def cmd_schedule(a):
    if a.action == "add":
        if bool(a.daily) == bool(a.every): sys.exit("Use exactly one of --daily HH:MM or --every MINUTES")
        if not (a.task_name and a.cmd): sys.exit("--task-name and --cmd are required")
        req = {"type": "task_add", "name": a.task_name, "cmd": a.cmd, "kind": "daily" if a.daily else "interval",
               "time": a.daily, "minutes": a.every}
    elif a.action == "list":
        req = {"type": "task_list"}
    else:
        if not a.arg: sys.exit("task id required")
        req = {"type": "task_" + a.action, "task_id": a.arg}
    m = request(a.name, req, "task_reply", a.timeout)
    if not m: sys.exit("No reply (PC offline, paused, or waiting for user approval).")
    if not m.get("ok"): sys.exit("Failed: " + m.get("msg", ""))
    if a.action == "list":
        for t in m.get("tasks", []):
            when = f"daily {t.get('time')}" if t["kind"] == "daily" else f"every {t.get('minutes')} min"
            print(f"{t['id']}\t{'on ' if t['enabled'] else 'off'}\t{when}\t{t['name']}\tlast={t.get('last_status')}\t{t['source']}")
        if not m.get("tasks"): print("(no tasks)")
    else:
        print(m.get("msg"), (m.get("task") or {}).get("id", ""))
    return 0


def cmd_events(a):
    d, dev = get_dev(a.name); rl = relay_of(dev)
    cur = dev.get("event_id", 0); end = time.time() + a.wait; printed = 0
    while True:
        rows = rl.fetch(dev["sid"] + "e", cur, not_sender="c", limit=50)
        while rows:
            for r in rows:
                cur = max(cur, r["id"])
                try: m = R.unseal(dev["k_p2c"], r["payload"], dev["sid"] + "p")
                except Exception: continue
                if m.get("type") == "event":
                    print(json.dumps({"event": m["event"], "time": m.get("ts"), "host": m.get("host"), "data": m.get("data")},
                                     ensure_ascii=False)); printed += 1
            rows = rl.fetch(dev["sid"] + "e", cur, not_sender="c", limit=50)
        if printed or time.time() >= end: break
        time.sleep(2)
    if not a.peek:
        d[a.name]["event_id"] = cur; save(d)
    return 0


def cmd_put(a):
    """Upload a local file to the PC (lands in Downloads\\Phone)."""
    import hashlib
    data = open(a.file, "rb").read(); CH = 150000
    n = max(1, -(-len(data) // CH)); sha = hashlib.sha256(data).hexdigest()
    d, dev = get_dev(a.name)
    rid = uuid.uuid4().hex[:12]; last = max(0, relay_last(dev) - 50)
    send(dev, {"type": "put_meta", "id": rid, "name": os.path.basename(a.file), "size": len(data), "sha256": sha, "chunks": n, "cs": CH})
    end = time.time() + a.timeout; ready = False
    while time.time() < end and not ready:
        for rid2, m in read_rows(dev, relay_of(dev).fetch(dev["sid"], last, not_sender="c")):
            last = max(last, rid2)
            if m.get("id") == rid and m.get("type") == "put_error": sys.exit("PC says: " + m.get("error", "error"))
            if m.get("id") == rid and m.get("type") == "put_ready": ready = True
        if not ready: time.sleep(1)
    if not ready: sys.exit("No reply (PC offline, paused, or waiting for the user to approve).")
    for i in range(n):
        send(dev, {"type": "put_chunk", "id": rid, "i": i, "d": base64.b64encode(data[i * CH:(i + 1) * CH]).decode()})
    save(d)
    while time.time() < end:
        for rid2, m in read_rows(dev, relay_of(dev).fetch(dev["sid"], last, not_sender="c")):
            last = max(last, rid2)
            if m.get("id") == rid and m.get("type") == "put_error": sys.exit("PC says: " + m.get("error", "error"))
            if m.get("id") == rid and m.get("type") == "put_done": print(f"uploaded -> {m['path']} ({m['size']} bytes, sha256 ok)"); return 0
        time.sleep(1)
    sys.exit("Timed out waiting for the PC to confirm.")


def cmd_ls(a):
    m = request(a.name, {"type": "listdir", "path": a.path or ""}, "dirlist", a.timeout)
    if not m: sys.exit("No reply (PC offline, paused, or waiting for the user to approve).")
    if m.get("error"): sys.exit("PC says: " + m["error"])
    print(json.dumps(m, ensure_ascii=False, indent=1) if a.json else "\n".join(("[D] " if e["dir"] else "    ") + e["p"] + ("" if e["dir"] else f"  ({e['size']} bytes)") for e in m["entries"]))
    if m.get("truncated"): print(f"... showing {len(m['entries'])} of {m['total']}", file=sys.stderr)
    return 0


def cmd_watch(a):
    """Notifications feed: prints one JSON line per PC event and per online/offline change. Meant to be wrapped by a notifier (e.g. WhatsApp)."""
    d = load(); names = a.names or list(d)
    if not names: sys.exit("no paired devices")
    for n in names:
        if n not in d: sys.exit(f"unknown device '{n}'")
    state = {n: None for n in names}; cur = {n: d[n].get("event_id", 0) for n in names}
    end = time.time() + a.duration if a.duration else None
    def out(o): print(json.dumps(o, ensure_ascii=False), flush=True)
    while True:
        for n in names:
            dev = d[n]
            try:
                rl = relay_of(dev)
                rows = rl.fetch(dev["sid"] + "e", cur[n], not_sender="c", limit=50)
                while rows:
                    for r in rows:
                        cur[n] = max(cur[n], r["id"])
                        try: m = R.unseal(dev["k_p2c"], r["payload"], dev["sid"] + "p")
                        except Exception: continue
                        if m.get("type") == "event":
                            out({"kind": "event", "pc": n, "event": m["event"], "time": m.get("ts"), "data": m.get("data")})
                    rows = rl.fetch(dev["sid"] + "e", cur[n], not_sender="c", limit=50)
                age = None
                for _, m in read_rows(dev, rl.fetch(dev["sid"] + "h", 0, not_sender="c", limit=3, desc=True)):
                    if m.get("type") == "heartbeat": age = time.time() - m.get("ts", 0); break
                online = age is not None and age < a.offline_after
                if state[n] is not None and online != state[n]:
                    out({"kind": "presence", "pc": n, "online": online, "last_seen_sec": None if age is None else int(age), "time": int(time.time())})
                state[n] = online
            except Exception as e:
                out({"kind": "error", "pc": n, "error": str(e)})
        if end and time.time() >= end: break
        time.sleep(a.interval)
    return 0


def cmd_unpair(a):
    d, _ = get_dev(a.name); del d[a.name]; save(d); print("removed locally. (Also press Unpair in the PC app.)"); return 0


def main():
    ap = argparse.ArgumentParser(description="Assistant.AI controller")
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("signin"); s.add_argument("email"); s.add_argument("--password"); s.add_argument("--url"); s.add_argument("--key"); s.set_defaults(f=cmd_signin)
    s = sp.add_parser("signout"); s.set_defaults(f=cmd_signout)
    s = sp.add_parser("pair"); s.add_argument("string"); s.add_argument("--name"); s.add_argument("--ctl-name"); s.add_argument("--timeout", type=int, default=300); s.set_defaults(f=cmd_pair)
    s = sp.add_parser("list"); s.set_defaults(f=cmd_list)
    for n, f in (("info", cmd_info), ("ping", cmd_ping), ("stop", cmd_stop)):
        s = sp.add_parser(n); s.add_argument("name"); s.add_argument("--timeout", type=int, default=30); s.set_defaults(f=f)
    s = sp.add_parser("run"); s.add_argument("name"); s.add_argument("command"); s.add_argument("--timeout", type=int, default=120)
    s.add_argument("--cwd"); s.add_argument("--json", action="store_true"); s.set_defaults(f=cmd_run)
    s = sp.add_parser("getfile"); s.add_argument("name"); s.add_argument("path"); s.add_argument("--out"); s.add_argument("--timeout", type=int, default=300); s.set_defaults(f=cmd_getfile)
    s = sp.add_parser("screenshot"); s.add_argument("name"); s.add_argument("--out"); s.add_argument("--timeout", type=int, default=120)
    s.set_defaults(f=cmd_getfile, shot=True, path=None)
    s = sp.add_parser("put"); s.add_argument("name"); s.add_argument("file"); s.add_argument("--timeout", type=int, default=300); s.set_defaults(f=cmd_put)
    s = sp.add_parser("ls"); s.add_argument("name"); s.add_argument("path", nargs="?"); s.add_argument("--json", action="store_true"); s.add_argument("--timeout", type=int, default=60); s.set_defaults(f=cmd_ls)
    s = sp.add_parser("watch"); s.add_argument("names", nargs="*"); s.add_argument("--interval", type=int, default=5)
    s.add_argument("--offline-after", type=int, default=90); s.add_argument("--duration", type=int, default=0); s.set_defaults(f=cmd_watch)
    s = sp.add_parser("schedule"); s.add_argument("name"); s.add_argument("action", choices=["add", "list", "remove", "enable", "disable", "run"])
    s.add_argument("arg", nargs="?"); s.add_argument("--task-name"); s.add_argument("--cmd"); s.add_argument("--daily"); s.add_argument("--every", type=int)
    s.add_argument("--timeout", type=int, default=60); s.set_defaults(f=cmd_schedule)
    def pos(sub):
        sub.add_argument("--ref"); sub.add_argument("--norm", action="store_true"); sub.add_argument("--timeout", type=int, default=120)
    s = sp.add_parser("click"); s.add_argument("name"); s.add_argument("x"); s.add_argument("y"); s.add_argument("--button", default="left", choices=["left", "right", "middle"]); s.add_argument("--double", action="store_true"); pos(s); s.set_defaults(f=cmd_click)
    s = sp.add_parser("move"); s.add_argument("name"); s.add_argument("x"); s.add_argument("y"); pos(s); s.set_defaults(f=cmd_move)
    s = sp.add_parser("drag"); s.add_argument("name"); [s.add_argument(k) for k in ("x1", "y1", "x2", "y2")]; s.add_argument("--button", default="left", choices=["left", "right", "middle"]); pos(s); s.set_defaults(f=cmd_drag)
    s = sp.add_parser("scroll"); s.add_argument("name"); s.add_argument("dy", type=int, help="notches, positive = down"); s.add_argument("--dx", type=int, default=0); s.add_argument("--x"); s.add_argument("--y"); pos(s); s.set_defaults(f=cmd_scroll)
    s = sp.add_parser("type"); s.add_argument("name"); s.add_argument("text"); s.add_argument("--enter", action="store_true"); pos(s); s.set_defaults(f=cmd_type)
    s = sp.add_parser("key"); s.add_argument("name"); s.add_argument("combos", nargs="+"); pos(s); s.set_defaults(f=cmd_key)
    s = sp.add_parser("session"); s.add_argument("name"); s.add_argument("action", choices=["start", "stop"]); s.add_argument("--timeout", type=int, default=120); s.set_defaults(f=cmd_session)
    s = sp.add_parser("power"); s.add_argument("name"); s.add_argument("op", choices=["lock", "sleep", "restart", "shutdown", "cancel"]); s.add_argument("--yes", action="store_true"); s.add_argument("--timeout", type=int, default=120); s.set_defaults(f=cmd_power)
    s = sp.add_parser("agent"); s.add_argument("name"); s.add_argument("step", nargs="?"); s.add_argument("args", nargs="*"); s.add_argument("--catalog", action="store_true"); s.add_argument("--plan"); s.add_argument("--plan-file"); s.add_argument("--timeout", type=int, default=180); s.set_defaults(f=cmd_agent)
    s = sp.add_parser("wake"); s.add_argument("mac"); s.add_argument("--broadcast", default="255.255.255.255"); s.set_defaults(f=cmd_wake)
    s = sp.add_parser("site"); s.add_argument("name"); s.add_argument("action", choices=["add", "list", "remove", "check", "enable", "disable"])
    s.add_argument("arg", nargs="?"); s.add_argument("--url"); s.add_argument("--site-name"); s.add_argument("--interval", type=int, default=15); s.add_argument("--keyword")
    s.add_argument("--login", choices=["basic", "form", "cookie"]); s.add_argument("--user"); s.add_argument("--login-url"); s.add_argument("--user-field"); s.add_argument("--pass-field")
    s.add_argument("--timeout", type=int, default=180); s.set_defaults(f=cmd_site)
    s = sp.add_parser("events"); s.add_argument("name"); s.add_argument("--wait", type=int, default=0); s.add_argument("--peek", action="store_true"); s.set_defaults(f=cmd_events)
    s = sp.add_parser("unpair"); s.add_argument("name"); s.set_defaults(f=cmd_unpair)
    a = ap.parse_args()
    try: sys.exit(a.f(a))
    except R.RelayError as e: sys.exit(f"Relay error: {e}")


if __name__ == "__main__":
    main()
