#!/usr/bin/env python3
"""
Local admin for the Sean Amador works site.

    python3 admin/server.py          # then open http://127.0.0.1:4321/admin/

- Edits content.json (the file the public site reads).
- Signs Cloudinary uploads using the keys in .env (never sent to the browser
  except the public api_key + cloud name, never committed).
- "Publish" commits content.json and pushes it to GitHub (GitHub Pages rebuilds).

Only listens on 127.0.0.1. Standard library only — nothing to install.
"""
import datetime
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTENT = os.path.join(ROOT, "content.json")
BACKUPS = os.path.join(ROOT, "admin", "backups")
PORT = int(os.environ.get("ADMIN_PORT", "4321"))
UA = "Mozilla/5.0 (Macintosh) works-admin"


# ---------- config ----------------------------------------------------------
def load_env():
    env = {}
    path = os.path.join(ROOT, ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v for k, v in os.environ.items() if k.startswith(("CLOUDINARY_", "GOATCOUNTER_"))})
    return env


def cloudinary_config():
    env = load_env()
    cfg = {
        "cloud_name": env.get("CLOUDINARY_CLOUD_NAME", ""),
        "api_key": env.get("CLOUDINARY_API_KEY", ""),
        "api_secret": env.get("CLOUDINARY_API_SECRET", ""),
        "folder": env.get("CLOUDINARY_FOLDER", "seanamador/photography"),
    }
    url = env.get("CLOUDINARY_URL", "")  # cloudinary://KEY:SECRET@CLOUD
    m = re.match(r"cloudinary://([^:]+):([^@]+)@(.+)", url)
    if m:
        cfg["api_key"], cfg["api_secret"], cfg["cloud_name"] = m.group(1), m.group(2), m.group(3)
    cfg["ok"] = all(cfg[k] for k in ("cloud_name", "api_key", "api_secret"))
    return cfg


def cld_signature(params, secret):
    to_sign = "&".join(f"{k}={params[k]}" for k in sorted(params) if params[k] not in ("", None))
    return hashlib.sha1((to_sign + secret).encode()).hexdigest()


# ---------- link lookup -----------------------------------------------------
IG_ALPHA = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def ig_date(code):
    n = 0
    for c in code[:11]:
        if c not in IG_ALPHA:
            return ""
        n = n * 64 + IG_ALPHA.index(c)
    ms = (n >> 23) + 1314220021721
    try:
        return datetime.datetime.fromtimestamp(ms / 1000, datetime.UTC).date().isoformat()
    except (OverflowError, ValueError, OSError):
        return ""


def fetch(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def yt_views(vid):
    try:
        h = fetch(f"https://www.youtube.com/watch?v={vid}", timeout=15)
    except Exception:
        return None
    m = re.search(r'"videoDetails":\{.*?"viewCount":"(\d+)"', h) or re.search(r'itemprop="interactionCount" content="(\d+)"', h)
    return int(m.group(1)) if m else None


def views_for(ids):
    from concurrent.futures import ThreadPoolExecutor
    ids = [i for i in dict.fromkeys(ids) if re.fullmatch(r"[\w-]{6,20}", str(i))][:300]
    with ThreadPoolExecutor(6) as ex:
        return {i: v for i, v in zip(ids, ex.map(yt_views, ids)) if v is not None}


# ---------- visitor stats (GoatCounter API, read-only key in .env) ----------
GC_CACHE = {}
GC_LOCK = threading.Lock()  # one batch at a time: GoatCounter allows ~4 requests/second


class StatsError(Exception):
    pass


def gc_get(code, key, path, params):
    url = f"https://{code}.goatcounter.com/api/v0/{path}?" + urllib.parse.urlencode(params)
    for attempt in range(3):
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "User-Agent": UA,
                                                   "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                try:
                    wait = float(e.headers.get("X-Rate-Limit-Reset") or 1.5)
                except ValueError:
                    wait = 1.5
                time.sleep(min(max(wait, 0.5), 5))
                continue
            if e.code in (401, 403):
                raise StatsError("GoatCounter didn't accept the API key. Check GOATCOUNTER_API_KEY in .env "
                                 "(the key needs the “Read statistics” permission), then restart the admin.")
            if e.code == 404:
                raise StatsError(f"GoatCounter has no site called “{code}”. Check the code in Site settings.")
            raise StatsError(f"GoatCounter answered with error {e.code}.")
        except urllib.error.URLError as e:
            raise StatsError(f"Couldn't reach GoatCounter ({e.reason}). Are you online?")
    raise StatsError("GoatCounter is rate-limiting; try again in a few seconds.")


def visitor_stats(days):
    try:
        code = (json.load(open(CONTENT, encoding="utf-8")).get("analytics") or {}).get("goatcounter", "")
    except (OSError, ValueError):
        code = ""
    key = load_env().get("GOATCOUNTER_API_KEY", "")
    if not code or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,48}", code):
        return {"setup": "code"}
    if not key:
        return {"setup": "key", "code": code}
    days = days if days in (7, 30, 90, 365) else 30

    with GC_LOCK:
        hit = GC_CACHE.get((code, key, days))
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        now = datetime.datetime.now().astimezone()
        start = (now - datetime.timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        end = now.astimezone(datetime.UTC).replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        p = {"start": start.astimezone(datetime.UTC).strftime(fmt), "end": end.strftime(fmt)}
        calls = [("total", "stats/total", p),
                 ("hits", "stats/hits", {**p, "limit": 100, "group": "day"}),
                 ("refs", "stats/toprefs", {**p, "limit": 10}),
                 ("locations", "stats/locations", {**p, "limit": 10}),
                 ("browsers", "stats/browsers", {**p, "limit": 8}),
                 ("systems", "stats/systems", {**p, "limit": 8}),
                 ("sizes", "stats/sizes", {**p, "limit": 8})]
        raw = {}
        for i, (name, path, params) in enumerate(calls):
            if i:
                time.sleep(0.3)
            raw[name] = gc_get(code, key, path, params)

    # Daily visitors to pages (events = plays are counted separately)
    day_list = [(start + datetime.timedelta(days=i)).date().isoformat() for i in range(days)]
    daily = dict.fromkeys(day_list, 0)
    pages, plays = [], []
    for h in raw["hits"].get("hits") or []:
        row = {"path": h.get("path", ""), "title": h.get("title", ""), "count": h.get("count", 0)}
        (plays if h.get("event") else pages).append(row)
        if not h.get("event"):
            for s in h.get("stats") or []:
                if s.get("day") in daily:
                    daily[s["day"]] += s.get("daily", 0)
    pick = lambda name: [{"name": s.get("name") or "(unknown)", "count": s.get("count", 0)}
                         for s in raw[name].get("stats") or []]
    tot = raw["total"]
    out = {
        "code": code, "days": days, "start": day_list[0], "end": day_list[-1],
        "visitors": sum(r["count"] for r in pages), "plays": tot.get("total_events", 0),
        "daily": [{"day": d, "n": daily[d]} for d in day_list],
        "pages": pages, "plays_list": plays,
        "refs": pick("refs"), "locations": pick("locations"),
        "browsers": pick("browsers"), "systems": pick("systems"), "sizes": pick("sizes"),
        "fetched": now.isoformat(timespec="seconds"),
    }
    GC_CACHE[(code, key, days)] = (time.time(), out)
    return out


def resolve_link(raw):
    raw = raw.strip()
    u = urllib.parse.urlparse(raw if "://" in raw else "https://" + raw)
    host = u.netloc.lower().removeprefix("www.").removeprefix("m.")
    yt_id = None
    if host == "youtu.be":
        yt_id = u.path.strip("/").split("/")[0]
    elif host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        q = urllib.parse.parse_qs(u.query)
        if "v" in q:
            yt_id = q["v"][0]
        else:
            m = re.match(r"/(?:embed|shorts|live|v)/([\w-]{6,})", u.path)
            yt_id = m.group(1) if m else None
    if yt_id:
        title, date = "", ""
        try:
            o = json.loads(fetch("https://www.youtube.com/oembed?format=json&url="
                                 + urllib.parse.quote(f"https://www.youtube.com/watch?v={yt_id}")))
            title = o.get("title", "")
        except Exception:
            pass
        try:
            m = re.search(r'itemprop="uploadDate" content="(\d{4}-\d{2}-\d{2})',
                          fetch(f"https://www.youtube.com/watch?v={yt_id}"))
            date = m.group(1) if m else ""
        except Exception:
            pass
        return {"kind": "yt", "ref": yt_id, "id": "yt-" + yt_id, "title": title, "date": date,
                "views": yt_views(yt_id)}
    if host == "instagram.com":
        m = re.match(r"/(?:[\w.]+/)?(p|reel|reels|tv)/([\w-]+)", u.path)
        if m:
            kind = "reel" if m.group(1) in ("reel", "reels") else "p"
            code = m.group(2)
            return {"kind": "ig", "ref": f"{kind}/{code}", "id": "ig-" + code, "title": "", "date": ig_date(code)}
    raise ValueError("Paste a YouTube or Instagram post/reel link")


# ---------- content ---------------------------------------------------------
def validate(data):
    if not isinstance(data, dict) or not isinstance(data.get("sections"), list):
        raise ValueError("content must have a sections list")
    gc = (data.get("analytics") or {}).get("goatcounter", "")
    if gc and not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,48}", gc):
        raise ValueError("GoatCounter code: use only lowercase letters, numbers and dashes")
    for s in data["sections"]:
        if not s.get("key") or not isinstance(s.get("items"), list):
            raise ValueError("every section needs a key and items")
        if s.get("sort") not in ("date-desc", "date-asc", "manual"):
            raise ValueError(f"bad sort on {s['key']}")
        for it in s["items"]:
            if it.get("kind") not in ("yt", "ig", "photo", "album") or not it.get("id"):
                raise ValueError("every item needs an id and a kind")
            d = it.get("date", "")
            if d and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
                raise ValueError(f"bad date {d!r} on {it.get('title')!r}")
            if it["kind"] == "album":
                # an album holds photos and Instagram posts (no videos, no albums inside albums)
                if s.get("layout") != "photo":
                    raise ValueError(f"album {it.get('title')!r} can only be in a photo section")
                if not isinstance(it.get("items"), list):
                    raise ValueError(f"album {it.get('title')!r} needs an items list")
                for m in it["items"]:
                    if m.get("kind") not in ("photo", "ig") or not m.get("id"):
                        raise ValueError(f"album {it.get('title')!r} can only hold photos and Instagram posts")


def save_content(data):
    validate(data)
    os.makedirs(BACKUPS, exist_ok=True)
    if os.path.exists(CONTENT):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(CONTENT, os.path.join(BACKUPS, f"content-{stamp}.json"))
        for old in sorted(os.listdir(BACKUPS))[:-30]:
            os.remove(os.path.join(BACKUPS, old))
    tmp = CONTENT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, CONTENT)


def git(*args):
    p = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=120)
    return p.returncode, (p.stdout + p.stderr).strip()


def git_status():
    _, dirty = git("status", "--porcelain", "--", "content.json")
    _, ahead = git("rev-list", "--count", "@{u}..HEAD")
    return {"unpublished": bool(dirty.strip()) or (ahead.strip() not in ("", "0"))}


def publish(message):
    out = []
    code, o = git("add", "content.json"); out.append(o)
    code, staged = git("diff", "--cached", "--name-only")
    if staged.strip():
        msg = (message or "Update works").strip()[:200]
        code, o = git("commit", "-m", msg); out.append(o)
        if code:
            raise RuntimeError("\n".join(out))
    code, o = git("push"); out.append(o)
    if code:
        raise RuntimeError("\n".join(x for x in out if x))
    return "\n".join(x for x in out if x) or "Up to date"


# ---------- http ------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "works-admin"

    def log_message(self, fmt, *args):
        sys.stderr.write("  " + (fmt % args) + "\n")

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        if not self._host_ok():
            return self.send_error(403)
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/content":
            return self._json(json.load(open(CONTENT, encoding="utf-8")))
        if path == "/api/status":
            c = cloudinary_config()
            return self._json({"cloudinary": c["ok"], "cloud_name": c["cloud_name"], "folder": c["folder"],
                               **git_status()})
        if path == "/api/stats":
            if self.headers.get("X-Admin") != "1":
                return self.send_error(403)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try:
                return self._json(visitor_stats(int((q.get("days") or ["30"])[0])))
            except ValueError:
                return self._json({"error": "days must be a number"}, 400)
            except StatsError as e:
                return self._json({"error": str(e)}, 502)
        return self._static(path)

    def do_PUT(self):
        return self.do_POST()

    def do_POST(self):
        # Local-only + custom header: a web page elsewhere can't call this API.
        if not self._host_ok() or self.headers.get("X-Admin") != "1":
            return self.send_error(403)
        path = urllib.parse.urlparse(self.path).path
        try:
            body = self._body()
            if path == "/api/content":
                save_content(body)
                return self._json({"ok": True})
            if path == "/api/resolve":
                return self._json(resolve_link(body.get("url", "")))
            if path == "/api/views":
                return self._json(views_for(body.get("ids", [])))
            if path == "/api/sign":
                c = cloudinary_config()
                if not c["ok"]:
                    return self._json({"error": "Cloudinary isn't set up — add your keys to .env"}, 400)
                params = {"folder": c["folder"], "image_metadata": "true", "timestamp": str(int(time.time()))}
                return self._json({**params, "api_key": c["api_key"], "cloud_name": c["cloud_name"],
                                   "signature": cld_signature(params, c["api_secret"])})
            if path == "/api/destroy":
                c = cloudinary_config()
                pid = str(body.get("public_id", ""))
                if not c["ok"] or not pid:
                    return self._json({"error": "missing public_id or Cloudinary keys"}, 400)
                params = {"public_id": pid, "timestamp": str(int(time.time())), "invalidate": "true"}
                form = {**params, "api_key": c["api_key"], "signature": cld_signature(params, c["api_secret"])}
                req = urllib.request.Request(
                    f"https://api.cloudinary.com/v1_1/{c['cloud_name']}/image/destroy",
                    data=urllib.parse.urlencode(form).encode(), method="POST")
                with urllib.request.urlopen(req, timeout=20) as r:
                    return self._json(json.loads(r.read()))
            if path == "/api/publish":
                return self._json({"ok": True, "log": publish(body.get("message", ""))})
            return self.send_error(404)
        except (ValueError, RuntimeError) as e:
            return self._json({"error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            return self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def _static(self, path):
        rel = urllib.parse.unquote(path).lstrip("/")
        if rel in ("", "admin", "admin/"):
            rel = "index.html" if rel == "" else "admin/index.html"
        parts = rel.split("/")
        # never serve dotfiles (.env, .git) or backups
        if any(p.startswith(".") for p in parts) or rel.startswith("admin/backups") or rel.endswith(".py"):
            return self.send_error(404)
        full = os.path.realpath(os.path.join(ROOT, rel))
        if not full.startswith(ROOT + os.sep) or not os.path.isfile(full):
            return self.send_error(404)
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        data = open(full, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}/admin/"
    c = cloudinary_config()
    print(f"\n  Works admin → {url}")
    print(f"  Site preview → http://127.0.0.1:{PORT}/")
    print(f"  Cloudinary: {'connected (' + c['cloud_name'] + ')' if c['ok'] else 'not set — copy .env.example to .env'}")
    print(f"  Visitor stats: {'API key found' if load_env().get('GOATCOUNTER_API_KEY') else 'no GOATCOUNTER_API_KEY in .env'}")
    print("  Ctrl+C to stop\n")
    if "--no-open" not in sys.argv:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
