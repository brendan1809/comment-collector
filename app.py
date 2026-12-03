#!/usr/bin/env python3
"""
app.py - point-and-click interface for comment_scraper.py.

    python app.py

Opens http://localhost:8765 in your browser. Paste a post URL, press Start,
log in in the window that opens (first time only), and download the CSV.
Every finished collection is kept under ~/.comment-collector/runs so it can be
viewed and downloaded again later. Everything runs on your own computer;
nothing is sent anywhere else.
"""

import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright

import comment_scraper as cs

# When packaged with PyInstaller, bundled files live in sys._MEIPASS.
HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
HOST = "127.0.0.1"          # only reachable from this computer
PORT = int(os.environ.get("PORT", "8765"))
PROFILE = os.path.join(os.path.expanduser("~"), ".comment-scraper-profile")
RUNS_DIR = os.path.join(os.path.expanduser("~"), ".comment-collector", "runs")

# The Windows app is built without a console window, so there is no window to close.
# It quits from the "Quit app" button, or by itself once its browser tab has been
# closed for a few minutes (the page pings the server while it's open).
NO_CONSOLE = sys.stdout is None
IDLE_QUIT_SECONDS = int(os.environ.get("IDLE_QUIT_SECONDS", "180"))
LAST_SEEN = time.time()
SERVER = None
ACTIVE = ("starting", "installing", "waiting_login", "collecting")
RUN_ID = re.compile(r"^[\w-]{1,80}$")


def install_chromium():
    """Download Playwright's Chromium (one time, ~150 MB) using the driver bundled with Playwright."""
    from playwright._impl._driver import compute_driver_executable, get_driver_env
    flags = {"creationflags": 0x08000000} if sys.platform == "win32" else {}  # no extra console window
    subprocess.run([*compute_driver_executable(), "install", "chromium"],
                   env=get_driver_env(), check=True, capture_output=True, **flags)


def launch_browser(p, choice, on_installing):
    """choice: '' = automatic (Chrome, then Edge, then Chromium), or 'chrome' / 'msedge' / 'chromium'.
    Each browser gets its own saved-login folder, because profiles don't mix between browsers."""
    kw = {"headless": False, "viewport": {"width": 1280, "height": 900}}
    order = {"": ["chrome", "msedge", "chromium"]}.get(choice, [choice])
    last = None
    for ch in order:
        profile = PROFILE if ch == "chromium" else f"{PROFILE}-{ch}"
        try:
            return p.chromium.launch_persistent_context(
                profile, channel=None if ch == "chromium" else ch, **kw)
        except Exception as e:
            last = e
            if ch == "chromium" and "Executable doesn't exist" in str(e):
                on_installing()
                install_chromium()
                return p.chromium.launch_persistent_context(profile, **kw)
    raise last


# --------------------------------------------------------------------------- #
# Saved runs
# --------------------------------------------------------------------------- #
def run_path(run_id):
    return os.path.join(RUNS_DIR, run_id + ".json")


def load_run(run_id):
    if not RUN_ID.match(run_id or ""):
        return None
    try:
        with open(run_path(run_id), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def list_runs():
    runs = []
    if os.path.isdir(RUNS_DIR):
        for name in os.listdir(RUNS_DIR):
            if name.endswith(".json"):
                r = load_run(name[:-5])
                if r:
                    runs.append({k: r.get(k) for k in ("id", "url", "platform", "started", "state", "count", "replies")})
    return sorted(runs, key=lambda r: r.get("started") or "", reverse=True)


def csv_response(rows, platform, started):
    buf = io.StringIO()
    cs.write_csv_to(buf, rows, platform)
    name = f"comments_{platform}_{started:%Y%m%d_%H%M%S}.csv"
    return "﻿" + buf.getvalue(), {"Content-Disposition": f'attachment; filename="{name}"'}


class Job:
    def __init__(self, url, platform, max_rounds, delay, channel, skip_login):
        self.url, self.platform = url, platform
        self.max_rounds, self.delay, self.channel = max_rounds, delay, channel
        self.skip_login = skip_login
        self.state = "starting"       # starting | installing | waiting_login | collecting | done | stopped | error
        self.error = ""
        self.round = 0
        self.clicked = 0
        self.rows = []
        self.started = datetime.now()
        self.run_id = f"{self.started:%Y%m%d-%H%M%S}-{platform}"
        self.saved = False
        self.login_ok = threading.Event()
        self.stop = threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def progress(self, rnd, rows, new, clicked):
        self.round, self.rows, self.clicked = rnd, rows, self.clicked + clicked

    def run(self):
        try:
            self.collect()
        finally:
            self.save()

    def save(self):
        """Keep finished runs that found comments, so they can be opened again later."""
        if not self.rows:
            return
        try:
            os.makedirs(RUNS_DIR, exist_ok=True)
            data = {
                "id": self.run_id, "url": self.url, "platform": self.platform,
                "started": self.started.isoformat(timespec="seconds"), "state": self.state,
                "count": len(self.rows),
                "replies": sum(1 for r in self.rows if r.get("is_reply") == "yes"),
                "rows": self.rows,
            }
            tmp = run_path(self.run_id) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, run_path(self.run_id))
            self.saved = True
        except OSError:
            pass  # history is a convenience; the CSV download still works

    def collect(self):
        try:
            with sync_playwright() as p:
                ctx = launch_browser(p, self.channel or "", lambda: setattr(self, "state", "installing"))
                self.state = "starting"
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.goto(self.url, wait_until="domcontentloaded")
                    if self.skip_login:
                        page.wait_for_timeout(4000)
                    else:
                        self.state = "waiting_login"
                        while not self.login_ok.wait(0.5):
                            if self.stop.is_set():
                                self.state = "stopped"
                                return
                    self.state = "collecting"
                    self.rows = cs.scrape(
                        page, self.platform, self.max_rounds, patience=6, delay=self.delay,
                        on_progress=self.progress, should_stop=self.stop.is_set,
                    )
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
            self.state = "stopped" if self.stop.is_set() else "done"
        except Exception as e:
            msg = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
            if "closed" in msg.lower():
                msg = "The browser window was closed."
            elif "Executable doesn't exist" in msg or "is not found at" in msg or "Chromium distribution" in msg:
                msg = "That browser isn't installed on this computer. Choose 'Automatic' under Advanced options."
            elif isinstance(e, subprocess.CalledProcessError):
                msg = "Couldn't download the browser. Check your internet connection and try again."
            self.error = msg
            self.state = "error"

    def status(self):
        return {
            "state": self.state, "error": self.error, "platform": self.platform,
            "url": self.url, "round": self.round, "max_rounds": self.max_rounds,
            "clicked": self.clicked, "count": len(self.rows),
            "replies": sum(1 for r in self.rows if r.get("is_reply") == "yes"),
            "elapsed": int((datetime.now() - self.started).total_seconds()),
            "latest": self.rows[-5:][::-1],
            "run_id": self.run_id,
        }


JOB = None
JOB_LOCK = threading.Lock()


def job_active():
    return bool(JOB and JOB.state in ACTIVE)


def quit_soon():
    """Stop any running collection, then shut the server down."""
    def go():
        if job_active():
            JOB.stop.set()
            time.sleep(1.5)
        if SERVER:
            SERVER.shutdown()
    threading.Thread(target=go, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass  # keep the terminal quiet

    def send(self, code, body, ctype="application/json", extra=None):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode() if ctype == "application/json" else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global LAST_SEEN
        LAST_SEEN = time.time()
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "ui.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if path == "/api/ping":
            return self.send(200, {"ok": True})
        if path == "/api/status":
            return self.send(200, JOB.status() if JOB else {"state": "idle"})
        if path == "/api/rows":
            return self.send(200, JOB.rows if JOB else [])
        if path == "/api/download":
            if not JOB or not JOB.rows:
                return self.send(404, {"error": "No comments yet"})
            body, headers = csv_response(JOB.rows, JOB.platform, JOB.started)
            return self.send(200, body, "text/csv; charset=utf-8", headers)
        if path == "/api/history":
            return self.send(200, list_runs())
        m = re.match(r"^/api/history/([\w-]+)(/csv)?$", path)
        if m:
            run = load_run(m.group(1))
            if not run:
                return self.send(404, {"error": "That collection isn't saved any more."})
            if m.group(2):
                started = datetime.fromisoformat(run["started"])
                body, headers = csv_response(run["rows"], run["platform"], started)
                return self.send(200, body, "text/csv; charset=utf-8", headers)
            return self.send(200, run)
        self.send(404, {"error": "Not found"})

    def do_POST(self):
        global JOB, LAST_SEEN
        LAST_SEEN = time.time()
        # Requiring JSON blocks other websites from silently posting to this local server.
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self.send(415, {"error": "JSON required"})
        try:
            data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except ValueError:
            return self.send(400, {"error": "Bad JSON"})

        if self.path == "/api/start":
            with JOB_LOCK:
                if job_active():
                    return self.send(409, {"error": "A collection is already running."})
                url = (data.get("url") or "").strip()
                if not re.match(r"^https?://", url):
                    return self.send(400, {"error": "Paste the full post link, starting with https://"})
                platform = data.get("platform") or cs.detect_platform(url)
                if platform not in cs.PLATFORMS:
                    return self.send(400, {"error": "That link isn't from Instagram, Facebook or X."})
                JOB = Job(
                    url, platform,
                    max_rounds=max(5, min(int(data.get("max_rounds") or 200), 5000)),
                    delay=max(0.5, min(float(data.get("delay") or 2.0), 30)),
                    channel=data.get("channel") if data.get("channel") in ("chrome", "msedge", "chromium") else "",
                    skip_login=bool(data.get("skip_login")),
                )
            return self.send(200, JOB.status())
        if self.path == "/api/continue" and JOB:
            JOB.login_ok.set()
            return self.send(200, {"ok": True})
        if self.path == "/api/stop" and JOB:
            JOB.stop.set()
            return self.send(200, {"ok": True})
        if self.path == "/api/history/delete":
            run_id = data.get("id") or ""
            if not RUN_ID.match(run_id):
                return self.send(400, {"error": "Bad id"})
            try:
                os.remove(run_path(run_id))
            except FileNotFoundError:
                pass
            return self.send(200, {"ok": True})
        if self.path == "/api/quit":
            self.send(200, {"ok": True})
            return quit_soon()
        self.send(404, {"error": "Not found"})


def idle_watchdog():
    """Without a console window, quit once the page has been gone for a while and nothing is running."""
    while True:
        time.sleep(15)
        if not job_active() and time.time() - LAST_SEEN > IDLE_QUIT_SECONDS:
            quit_soon()
            return


def main():
    global SERVER
    try:
        SERVER = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        # Already running (e.g. double-clicked twice): just open the existing one.
        webbrowser.open(f"http://localhost:{PORT}")
        return
    url = f"http://localhost:{PORT}"
    print(f"Comment Collector is running at {url}")
    print("Keep this window open while you use it. Close it (or press Ctrl+C) to quit.")
    if not os.environ.get("NO_BROWSER"):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    if NO_CONSOLE or os.environ.get("IDLE_QUIT"):
        threading.Thread(target=idle_watchdog, daemon=True).start()
    try:
        SERVER.serve_forever()
    except KeyboardInterrupt:
        print("\nBye!")


if __name__ == "__main__":
    main()
