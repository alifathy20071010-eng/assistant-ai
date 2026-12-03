# Site watch: the PC checks web pages on a schedule and reports NEW text.
# Credentials are encrypted at rest (Fernet). The Fernet key is wrapped with Windows DPAPI
# on Windows (only this Windows user on this PC can unwrap it). Elsewhere it sits in a 0600 file.
# Credentials never leave the PC: not in events, not in list replies, not in the audit log, not to the relay.
import os, re, json, time, uuid, gzip, zlib, socket, ipaddress, hashlib, threading, base64
import urllib.request, urllib.error, urllib.parse, http.cookiejar
from html.parser import HTMLParser

MAX_SITES = 20
MIN_INTERVAL = 5          # minutes
MAX_INTERVAL = 1440
DEFAULT_INTERVAL = 15
MAX_BODY = 2 * 1024 * 1024
MAX_LINES = 3000
SEEN_CAP = 6000
SHOW_LINES = 8
FAIL_ALERT = 3
TIMEOUT = 25
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AssistantAI-SiteWatch/1.0"
ALLOW_PRIVATE = os.environ.get("ASSISTANT_AI_ALLOW_PRIVATE") == "1"   # tests only


# ---------------- key protection ----------------
def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes
    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    inb = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))); outb = BLOB()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if protect:
        ok = fn(ctypes.byref(inb), "AssistantAI", None, None, None, 0, ctypes.byref(outb))
    else:
        ok = fn(ctypes.byref(inb), None, None, None, None, 0, ctypes.byref(outb))
    if not ok:
        raise OSError("DPAPI failed")
    res = ctypes.string_at(outb.pbData, outb.cbData)
    ctypes.windll.kernel32.LocalFree(outb.pbData)
    return res


class Vault:
    def __init__(self, folder):
        self.path = os.path.join(folder, "sites.key")
        self._f = None

    def _fernet(self):
        if self._f:
            return self._f
        from cryptography.fernet import Fernet
        key = None
        if os.path.exists(self.path):
            raw = open(self.path, "rb").read()
            if raw.startswith(b"DPAPI1:"):
                key = _dpapi(base64.b64decode(raw[7:]), False)
            elif raw.startswith(b"PLAIN1:"):
                key = raw[7:]
        if key is None:
            key = Fernet.generate_key()
            if os.name == "nt":
                blob = b"DPAPI1:" + base64.b64encode(_dpapi(key, True))
            else:
                blob = b"PLAIN1:" + key
            tmp = self.path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
            os.replace(tmp, self.path)
        self._f = Fernet(key)
        return self._f

    def seal(self, obj) -> str:
        return self._fernet().encrypt(json.dumps(obj).encode()).decode()

    def open(self, token: str):
        return json.loads(self._fernet().decrypt(token.encode()).decode())


# ---------------- url safety ----------------
def _public_ip(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    return not (a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified)


def check_url(url: str):
    """Raise ValueError unless url is a plain http(s) URL to a public host."""
    u = urllib.parse.urlsplit(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("Only http:// or https:// links are allowed.")
    if u.username or u.password:
        raise ValueError("Do not put the user name or password inside the link. Use the login fields.")
    if len(url) > 2000:
        raise ValueError("Link too long.")
    if not ALLOW_PRIVATE:
        try:
            infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
        except OSError:
            raise ValueError("Can't resolve that site name.")
        for i in infos:
            if not _public_ip(i[4][0]):
                raise ValueError("Links to this PC or the local network are blocked.")
    return url.strip()


# ---------------- text extraction ----------------
class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "ul", "ol", "table", "header", "footer", "nav", "pre", "blockquote", "dd", "dt"}
    SKIP = {"script", "style", "noscript", "head", "template", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []; self.skip = 0

    def handle_starttag(self, t, a):
        if t in self.SKIP: self.skip += 1
        elif t in self.BLOCK: self.out.append("\n")

    def handle_endtag(self, t):
        if t in self.SKIP: self.skip = max(0, self.skip - 1)
        elif t in self.BLOCK: self.out.append("\n")

    def handle_data(self, d):
        if not self.skip: self.out.append(d)


def extract_lines(body: str, ctype: str = ""):
    if "html" in ctype.lower() or re.search(r"<\s*(html|body|div|p)\b", body[:4000], re.I):
        p = _Text()
        try: p.feed(body); p.close()
        except Exception: pass
        text = "".join(p.out)
    else:
        text = body
    seen, lines = set(), []
    for ln in text.splitlines():
        ln = re.sub(r"\s+", " ", ln).strip()
        if len(ln) < 3 or ln in seen: continue
        seen.add(ln); lines.append(ln[:400])
        if len(lines) >= MAX_LINES: break
    return lines


def _h(line: str) -> str:
    return hashlib.sha1(line.encode("utf-8", "replace")).hexdigest()[:12]


class _Forms(HTMLParser):
    """Collects forms: action, method, inputs in order, and javascript:__doPostBack targets."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms = []; self.cur = None; self.postbacks = []

    def handle_starttag(self, t, a):
        a = {k: (v if v is not None else "") for k, v in a}
        if t == "form":
            self.cur = {"action": a.get("action", ""), "method": a.get("method", "get").lower(), "inputs": []}
            self.forms.append(self.cur)
        elif t in ("input", "button", "select", "textarea") and self.cur is not None and a.get("name"):
            ty = a.get("type", "submit" if t == "button" else "text").lower() if t != "textarea" else "text"
            self.cur["inputs"].append({"name": a["name"], "type": ty, "value": a.get("value", ""), "disabled": "disabled" in a, "checked": "checked" in a})
        elif t == "a":
            m = re.search(r"__doPostBack\(\s*'([^']*)'", a.get("href", ""))
            if m: self.postbacks.append(m.group(1))


def parse_login_form(html: str):
    p = _Forms()
    try: p.feed(html); p.close()
    except Exception: pass
    for f in p.forms:
        if any(i["type"] == "password" for i in f["inputs"]):
            return f, p.postbacks
    return None, p.postbacks


def has_password_form(html: str) -> bool:
    return parse_login_form(html)[0] is not None


def build_login_post(form, postbacks, user, password, user_field="", pass_field="", extra=None):
    """Return (data dict). Keeps every hidden/prefilled field (ASP.NET __VIEWSTATE etc.)."""
    data = {}
    pw = None; us = None; submit = None
    for i in form["inputs"]:
        if i["disabled"]: continue
        ty = i["type"]
        if ty == "password" and pw is None and (not pass_field or i["name"] == pass_field): pw = i["name"]
        elif ty in ("text", "email", "tel", "") and us is None and pw is None and (not user_field or i["name"] == user_field): us = i["name"]
        elif ty in ("submit", "image", "button") and submit is None: submit = i
        elif ty in ("checkbox", "radio"):
            if i["checked"]: data[i["name"]] = i["value"] if i["value"] else "on"      # only the ticked one, like a browser
        elif ty not in ("submit", "image", "button", "file", "reset"):
            data[i["name"]] = i["value"]
    if user_field: us = user_field
    if pass_field: pw = pass_field
    if not pw: raise ValueError("Could not find the password box on the login page.")
    if not us:
        for i in form["inputs"]:                     # fall back: any text-like box
            if i["type"] in ("text", "email", "tel", "") and not i["disabled"]: us = i["name"]; break
    if not us: raise ValueError("Could not find the user name box on the login page.")
    data[us] = user; data[pw] = password
    if submit: data[submit["name"]] = submit["value"] or "Login"
    elif "__EVENTTARGET" in data:
        pick = [t for t in postbacks if re.search(r"log|sign|btn|submit|enter|dakhol", t, re.I)] or postbacks
        if pick: data["__EVENTTARGET"] = pick[0]; data.setdefault("__EVENTARGUMENT", "")
    data.update(extra or {})
    return data


# ---------------- fetching ----------------
class _Redir(urllib.request.HTTPRedirectHandler):
    def __init__(self, origin_host, creds):
        self.origin, self.creds = origin_host, creds

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        if self.creds and urllib.parse.urlsplit(newurl).hostname != self.origin:
            raise ValueError("The site redirected to a different address while a login was in use. Stopped to protect the login.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read(resp):
    raw = resp.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        raise ValueError("Page is bigger than 2 MB.")
    enc = (resp.headers.get("Content-Encoding") or "").lower()
    try:
        if enc == "gzip": raw = gzip.decompress(raw)
        elif enc == "deflate": raw = zlib.decompress(raw)
    except Exception:
        raise ValueError("Could not decode the page.")
    cs = resp.headers.get_content_charset() or "utf-8"
    try: return raw.decode(cs, "replace"), resp.headers.get("Content-Type", "")
    except LookupError: return raw.decode("utf-8", "replace"), resp.headers.get("Content-Type", "")


def fetch(url: str, login=None):
    """Return (text, content_type). login: None | {kind: basic|form|cookie, ...}. Raises ValueError with a short message."""
    u = urllib.parse.urlsplit(url)
    jar = http.cookiejar.CookieJar()
    handlers = [urllib.request.HTTPCookieProcessor(jar), _Redir(u.hostname, bool(login))]
    opener = urllib.request.build_opener(*handlers)
    hdr = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.5",
           "Accept-Encoding": "gzip, deflate", "Accept-Language": "en,ar;q=0.8"}
    try:
        if login:
            k = login.get("kind")
            if k == "basic":
                tok = base64.b64encode(f"{login.get('user','')}:{login.get('password','')}".encode()).decode()
                hdr["Authorization"] = "Basic " + tok
            elif k == "cookie":
                hdr["Cookie"] = str(login.get("cookie", ""))
            elif k == "form":
                lu = check_url(login.get("login_url") or url)
                if urllib.parse.urlsplit(lu).hostname != u.hostname:
                    raise ValueError("The login page must be on the same site.")
                with opener.open(urllib.request.Request(lu, headers=hdr), timeout=TIMEOUT) as r:
                    page = _read(r)[0]; page_url = r.geturl()          # the site may redirect to its login page
                form, pbs = parse_login_form(page)
                if not form:
                    raise ValueError("No login form found on that page. Give the exact login page link.")
                data = build_login_post(form, pbs, login.get("user", ""), login.get("password", ""),
                                        login.get("user_field", ""), login.get("pass_field", ""), login.get("extra"))
                action = urllib.parse.urljoin(page_url, form["action"] or page_url)
                if urllib.parse.urlsplit(check_url(action)).hostname != u.hostname:
                    raise ValueError("The login form posts to a different site. Stopped to protect the login.")
                req = urllib.request.Request(action, data=urllib.parse.urlencode(data).encode(), headers=dict(hdr, **{"Content-Type": "application/x-www-form-urlencoded", "Referer": page_url}))
                with opener.open(req, timeout=TIMEOUT) as r:
                    after = _read(r)[0]
                if has_password_form(after):
                    raise ValueError("Login failed: the site showed the login form again. Check the user name and password.")
        with opener.open(urllib.request.Request(url, headers=hdr), timeout=TIMEOUT) as r:
            body, ctype = _read(r)
        if login and login.get("kind") in ("form", "cookie") and has_password_form(body):
            raise ValueError("The site is asking for a login (session expired or login refused).")
        return body, ctype
    except urllib.error.HTTPError as e:
        if e.code in (401, 403): raise ValueError(f"Login needed or refused (HTTP {e.code}).")
        raise ValueError(f"The site answered HTTP {e.code}.")
    except urllib.error.URLError as e:
        if isinstance(e.reason, ValueError): raise e.reason
        raise ValueError("Could not reach the site: " + str(e.reason)[:80])
    except (socket.timeout, TimeoutError):
        raise ValueError("The site took too long to answer.")
    except OSError as e:
        raise ValueError("Network error: " + str(e)[:80])


# ---------------- the watcher ----------------
class SiteWatcher:
    def __init__(self, folder, on_event, audit, log=lambda s: None):
        self.file = os.path.join(folder, "sites.json")
        self.vault = Vault(folder)
        self.on_event, self.audit, self.log = on_event, audit, log
        self.lock = threading.RLock()
        self.sites = self._load()
        self._quit = threading.Event()
        self._busy = set()

    def _load(self):
        try: return json.loads(open(self.file, encoding="utf-8").read()).get("sites", [])
        except Exception: return []

    def _save(self):
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"sites": self.sites}, f)
        os.replace(tmp, self.file)

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self._quit.set()

    @staticmethod
    def brief(s):
        return {"id": s["id"], "name": s["name"], "url": s["url"], "interval": s["interval"], "keyword": s.get("keyword", ""),
                "enabled": s["enabled"], "has_login": bool(s.get("cred")), "login_kind": s.get("login_kind", ""),
                "last_check": s.get("last_check", 0), "last_change": s.get("last_change", 0), "status": s.get("status", "new"),
                "error": s.get("error", ""), "baseline": s.get("baseline", False)}

    def list(self):
        with self.lock: return [self.brief(s) for s in self.sites]

    def get(self, sid):
        with self.lock:
            for s in self.sites:
                if s["id"] == sid: return s

    def add(self, name, url, interval=DEFAULT_INTERVAL, keyword="", login=None):
        url = check_url(url)
        name = (name or urllib.parse.urlsplit(url).hostname or "site").strip()[:60]
        try: interval = int(interval or DEFAULT_INTERVAL)
        except (TypeError, ValueError): raise ValueError("Interval must be a number of minutes.")
        if not MIN_INTERVAL <= interval <= MAX_INTERVAL:
            raise ValueError(f"Interval must be between {MIN_INTERVAL} and {MAX_INTERVAL} minutes.")
        with self.lock:
            if len(self.sites) >= MAX_SITES: raise ValueError(f"Max {MAX_SITES} sites.")
            if any(s["url"] == url for s in self.sites): raise ValueError("This link is already being watched.")
        cred, kind = "", ""
        if login:
            kind = login.get("kind")
            if kind not in ("basic", "form", "cookie"): raise ValueError("Login type must be basic, form or cookie.")
            need = {"basic": ("user", "password"), "form": ("user", "password"), "cookie": ("cookie",)}[kind]
            if not all(str(login.get(k, "")).strip() for k in need): raise ValueError("Login details are incomplete.")
            clean = {k: v for k, v in login.items() if k in ("kind", "user", "password", "cookie", "login_url", "user_field", "pass_field", "extra")}
            cred = self.vault.seal(clean)
        s = {"id": uuid.uuid4().hex[:8], "name": name, "url": url, "interval": interval, "keyword": (keyword or "").strip()[:60],
             "enabled": True, "cred": cred, "login_kind": kind, "seen": [], "baseline": False, "status": "new", "error": "",
             "fails": 0, "alerted": False, "last_check": 0, "last_change": 0, "next": 0}
        with self.lock:
            self.sites.append(s); self._save()
        threading.Thread(target=self.check, args=(s["id"],), daemon=True).start()     # baseline right away
        return s

    def remove(self, sid):
        with self.lock:
            n = len(self.sites); self.sites = [s for s in self.sites if s["id"] != sid]
            if len(self.sites) != n: self._save(); return True
        return False

    def set_enabled(self, sid, on):
        s = self.get(sid)
        if not s: return False
        s["enabled"] = bool(on); s["next"] = 0
        with self.lock: self._save()
        return True

    def _loop(self):
        while not self._quit.wait(3):
            now = time.time()
            for s in list(self.sites):
                if self._quit.is_set(): return
                if s["enabled"] and s["id"] not in self._busy and now >= s.get("next", 0):
                    self.check(s["id"])

    def check(self, sid):
        s = self.get(sid)
        if not s or sid in self._busy: return None
        self._busy.add(sid)
        try:
            return self._check(s)
        finally:
            self._busy.discard(sid)

    def _check(self, s):
        now = time.time()
        try:
            login = self.vault.open(s["cred"]) if s.get("cred") else None
            check_url(s["url"])
            body, ctype = fetch(s["url"], login)
            lines = extract_lines(body, ctype)
            if not lines: raise ValueError("The page has no readable text (it may need JavaScript).")
        except ValueError as e:
            return self._fail(s, str(e), now)
        except Exception as e:
            return self._fail(s, "Unexpected error: " + type(e).__name__, now)
        seen = set(s["seen"])
        new = [l for l in lines if _h(l) not in seen]
        kw = s.get("keyword", "").lower()
        shown = [l for l in new if kw in l.lower()] if kw else new
        with self.lock:
            first = not s["baseline"]
            s["seen"] = (s["seen"] + [_h(l) for l in new])[-SEEN_CAP:]
            s["baseline"] = True; s["fails"] = 0; s["error"] = ""; s["last_check"] = now
            s["next"] = now + s["interval"] * 60; s["status"] = "ok"
            recovered = s.get("alerted"); s["alerted"] = False
            if shown and not first: s["last_change"] = now
            self._save()
        if recovered:
            self.on_event("site_ok", id=s["id"], name=s["name"], url=s["url"])
        if first:
            self.audit(f"SITE WATCH baseline: {s['name']} ({len(lines)} lines)")
            return {"baseline": True, "lines": len(lines)}
        if shown:
            self.audit(f"SITE CHANGED: {s['name']} (+{len(shown)} new lines)")
            self.on_event("site_changed", id=s["id"], name=s["name"], url=s["url"],
                          added=[x[:200] for x in shown[:SHOW_LINES]], more=max(0, len(shown) - SHOW_LINES))
        return {"new": len(shown)}

    def _fail(self, s, msg, now):
        with self.lock:
            s["fails"] = s.get("fails", 0) + 1; s["error"] = msg[:160]; s["status"] = "error"; s["last_check"] = now
            s["next"] = now + min(s["interval"], 30) * 60 if s["fails"] < FAIL_ALERT else now + s["interval"] * 60
            alert = s["fails"] >= FAIL_ALERT and not s.get("alerted")
            if alert: s["alerted"] = True
            self._save()
        if alert:
            self.audit(f"SITE ERROR: {s['name']}: {msg[:80]}")
            self.on_event("site_error", id=s["id"], name=s["name"], url=s["url"], error=msg[:160])
        return {"error": msg}
