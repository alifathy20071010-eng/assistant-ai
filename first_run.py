"""First run: fill the shared relay address once, so the app is ready to sign in.

These two values are public by design (the phone page ships them in plain sight).
They only identify the project; every message on it is encrypted on this PC
before it is sent, and the server cannot read it.
"""
import json, os
from pathlib import Path

URL = "https://uoagppjmyqjmdjehdjcc.supabase.co"
KEY = "sb_publishable_32R612ovgKLy-EG3RItVpw_GHRf9RLn"

base = Path(os.environ.get("APPDATA") or Path.home()) / "AssistantAI"
base.mkdir(parents=True, exist_ok=True)
p = base / "state.json"

st = {}
if p.exists():
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        st = {}

changed = False
for k, v in (("url", URL), ("key", KEY)):
    if not st.get(k):
        st[k] = v
        changed = True

if changed:
    p.write_text(json.dumps(st, indent=1), encoding="utf-8")
    print("Settings written to", p)
else:
    print("Settings already present in", p, "- left untouched")
