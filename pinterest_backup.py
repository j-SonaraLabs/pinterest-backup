#!/usr/bin/env python3
"""pinterest-backup: download every pin you've saved on Pinterest to local storage.

Uses the official Pinterest API (v5), so it works reliably and covers secret
boards too. One-time setup requires a free Pinterest developer app:

  1) Create an app at https://developers.pinterest.com/ (trial access is fine
     for accessing your own account).
  2) In the app's settings, add this redirect URI:  http://localhost:8085/
  3) Authorize once:
       python pinterest_backup.py auth --app-id YOUR_ID --app-secret YOUR_SECRET
  4) Back up everything:
       python pinterest_backup.py download --out ~/PinterestBackup

Other useful commands:
       python pinterest_backup.py boards                    # list your boards
       python pinterest_backup.py download --board "Recipes"  # just one board

Re-running `download` is safe: files that already exist are skipped, so you
can use it as an incremental backup (e.g. from cron / Task Scheduler).
"""

import argparse
import base64
import json
import os
import re
import secrets
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

try:
    import requests
except ImportError:
    sys.exit("This tool needs the 'requests' package. Install it with:  pip install requests")

API_BASE = "https://api.pinterest.com/v5"
OAUTH_URL = "https://www.pinterest.com/oauth/"
SCOPES = "user_accounts:read,boards:read,boards:read_secret,pins:read,pins:read_secret"
CONFIG_PATH = Path.home() / ".pinterest_backup.json"
VIDEO_EXTS = (".mp4", ".m4v", ".mov", ".webm")


# --------------------------------------------------------------------------
# Config / token storage
# --------------------------------------------------------------------------

def load_config():
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text())
        except json.JSONDecodeError:
            print(f"Warning: {CONFIG_PATH} is corrupt, starting fresh.", file=sys.stderr)
    return {}


def save_config(cfg):
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))
    try:
        CONFIG_PATH.chmod(0o600)  # tokens inside: keep it private
    except OSError:
        pass


def token_request(app_id, app_secret, form):
    basic = base64.b64encode(f"{app_id}:{app_secret}".encode()).decode()
    r = requests.post(
        f"{API_BASE}/oauth/token",
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data=form,
        timeout=30,
    )
    if r.status_code != 200:
        raise SystemExit(f"Token request failed ({r.status_code}): {r.text[:300]}")
    return r.json()


def store_tokens(cfg, tok):
    cfg["access_token"] = tok["access_token"]
    cfg["expires_at"] = time.time() + tok.get("expires_in", 3600) - 120
    if tok.get("refresh_token"):
        cfg["refresh_token"] = tok["refresh_token"]
    save_config(cfg)


# --------------------------------------------------------------------------
# One-time OAuth flow (catches the redirect on localhost)
# --------------------------------------------------------------------------

class _CallbackHandler(BaseHTTPRequestHandler):
    result = {}
    expected_state = None

    def do_GET(self):
        q = parse_qs(urlparse(self.path).query)
        if "code" in q and q.get("state", [None])[0] == self.expected_state:
            type(self).result["code"] = q["code"][0]
            body = b"<h2>All set &mdash; you can close this tab and return to the terminal.</h2>"
        else:
            body = b"<h2>Waiting for Pinterest authorization&hellip;</h2>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # silence per-request logging
        pass


def cmd_auth(args):
    cfg = load_config()
    app_id = args.app_id or cfg.get("app_id") or input("Pinterest app ID: ").strip()
    app_secret = args.app_secret or cfg.get("app_secret") or input("Pinterest app secret: ").strip()
    redirect_uri = f"http://localhost:{args.port}/"
    state = secrets.token_urlsafe(16)

    url = OAUTH_URL + "?" + urlencode({
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "state": state,
    })

    print("Opening your browser for Pinterest authorization...")
    print(f"If nothing opens, paste this URL into a browser:\n\n{url}\n")
    print(f"Note: '{redirect_uri}' must be listed as a redirect URI in your app settings.")

    _CallbackHandler.expected_state = state
    _CallbackHandler.result = {}
    server = HTTPServer(("localhost", args.port), _CallbackHandler)
    server.timeout = 5
    webbrowser.open(url)

    deadline = time.time() + 300
    while "code" not in _CallbackHandler.result:
        if time.time() > deadline:
            sys.exit("Timed out waiting for authorization (5 minutes). Run 'auth' again.")
        server.handle_request()
    server.server_close()

    tok = token_request(app_id, app_secret, {
        "grant_type": "authorization_code",
        "code": _CallbackHandler.result["code"],
        "redirect_uri": redirect_uri,
    })
    cfg.update({"app_id": app_id, "app_secret": app_secret})
    store_tokens(cfg, tok)
    print(f"\nAuthorized. Tokens saved to {CONFIG_PATH}")
    print("You can now run:  python pinterest_backup.py download")


# --------------------------------------------------------------------------
# API client
# --------------------------------------------------------------------------

class PinterestClient:
    def __init__(self, cfg, token_override=None):
        self.cfg = cfg
        self.token_override = token_override
        self.session = requests.Session()

    def _token(self):
        if self.token_override:
            return self.token_override
        if not self.cfg.get("access_token"):
            sys.exit("Not authorized yet. Run:  python pinterest_backup.py auth")
        if time.time() > self.cfg.get("expires_at", 0) and self.cfg.get("refresh_token"):
            self._refresh()
        return self.cfg["access_token"]

    def _refresh(self):
        tok = token_request(self.cfg["app_id"], self.cfg["app_secret"], {
            "grant_type": "refresh_token",
            "refresh_token": self.cfg["refresh_token"],
        })
        store_tokens(self.cfg, tok)

    def get(self, path, params=None):
        for attempt in range(6):
            r = self.session.get(
                f"{API_BASE}{path}",
                headers={"Authorization": f"Bearer {self._token()}"},
                params=params,
                timeout=30,
            )
            if (r.status_code == 401 and attempt == 0
                    and self.cfg.get("refresh_token") and not self.token_override):
                self._refresh()
                continue
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After") or 0) or min(60, 5 * 2 ** attempt)
                print(f"  rate limited by Pinterest, waiting {wait}s...", file=sys.stderr)
                time.sleep(wait)
                continue
            if 500 <= r.status_code < 600:
                time.sleep(2 ** attempt)
                continue
            if r.status_code != 200:
                raise SystemExit(f"API error {r.status_code} on {path}: {r.text[:300]}")
            return r.json()
        raise SystemExit(f"Giving up on {path} after repeated errors.")

    def paginate(self, path, params=None):
        params = dict(params or {})
        while True:
            data = self.get(path, params)
            yield from data.get("items", [])
            bookmark = data.get("bookmark")
            if not bookmark:
                return
            params["bookmark"] = bookmark

    def boards(self):
        return self.paginate("/boards", {"page_size": 50})

    def board_pins(self, board_id):
        return self.paginate(f"/boards/{board_id}/pins", {"page_size": 50})


# --------------------------------------------------------------------------
# Media selection + downloading
# --------------------------------------------------------------------------

def _walk_urls(obj, found):
    """Collect every dict in the media blob that carries a URL."""
    if isinstance(obj, dict):
        url = obj.get("url")
        if isinstance(url, str) and url.startswith("http"):
            found.append(obj)
        for v in obj.values():
            _walk_urls(v, found)
    elif isinstance(obj, list):
        for v in obj:
            _walk_urls(v, found)


def pick_media_url(pin):
    """Best-effort: return (url, is_video). Prefers video files, else the largest image."""
    found = []
    _walk_urls(pin.get("media") or {}, found)
    videos = [f for f in found if urlparse(f["url"]).path.lower().endswith(VIDEO_EXTS)]
    pool = videos or found
    if not pool:
        return None, False
    best = max(pool, key=lambda f: (f.get("width") or 0) * (f.get("height") or 0))
    return best["url"], bool(videos)


def file_ext(url, is_video):
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    if ext and len(ext) <= 5:
        return ext
    return ".mp4" if is_video else ".jpg"


def sanitize(name):
    cleaned = re.sub(r"[^\w\-. ]+", "", name).strip().replace(" ", "_")
    return cleaned[:80] or "untitled"


def download_file(url, dest):
    if dest.exists() and dest.stat().st_size > 0:
        return "skipped"
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(4):
        try:
            with requests.get(url, stream=True, timeout=60) as r:
                if r.status_code == 429:
                    time.sleep(min(60, 5 * 2 ** attempt))
                    continue
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(1 << 16):
                        f.write(chunk)
            tmp.rename(dest)
            return "downloaded"
        except requests.RequestException as e:
            if attempt == 3:
                print(f"  download failed: {url} ({e})", file=sys.stderr)
                return "failed"
            time.sleep(2 ** attempt)
    return "failed"


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def _client(args):
    token = getattr(args, "token", None) or os.environ.get("PINTEREST_ACCESS_TOKEN")
    return PinterestClient(load_config(), token_override=token)


def cmd_boards(args):
    client = _client(args)
    print(f"{'BOARD ID':<20} {'PRIVACY':<8} {'PINS':>6}  NAME")
    for b in client.boards():
        print(f"{b.get('id', ''):<20} {b.get('privacy', ''):<8} "
              f"{str(b.get('pin_count', '?')):>6}  {b.get('name', '')}")


def cmd_download(args):
    client = _client(args)
    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)

    wanted = {w.lower() for w in (args.board or [])}
    boards = [b for b in client.boards()
              if not wanted or b["id"] in wanted or b.get("name", "").lower() in wanted]
    if not boards:
        sys.exit("No matching boards found. Run the 'boards' command to see what exists.")

    totals = {"downloaded": 0, "skipped": 0, "failed": 0, "no_media": 0}
    for b in boards:
        folder = out / f"{sanitize(b.get('name', 'board'))}_{b['id'][-6:]}"
        folder.mkdir(parents=True, exist_ok=True)
        print(f"\n== {b.get('name')} ({b.get('privacy', 'public')})  ->  {folder}")

        with open(folder / "pins.jsonl", "w", encoding="utf-8") as meta:
            for count, pin in enumerate(client.board_pins(b["id"]), start=1):
                if args.max_pins and count > args.max_pins:
                    break
                url, is_video = pick_media_url(pin)
                if not url:
                    totals["no_media"] += 1
                    status, local = "no media exposed by API", None
                else:
                    dest = folder / f"{pin['id']}{file_ext(url, is_video)}"
                    status = download_file(url, dest)
                    totals[status] += 1
                    local = dest.name if status != "failed" else None
                pin["_local_file"] = local
                meta.write(json.dumps(pin, ensure_ascii=False) + "\n")
                print(f"  {pin['id']}  {status}")

    print(f"\nDone. {totals['downloaded']} downloaded, {totals['skipped']} already present, "
          f"{totals['failed']} failed, {totals['no_media']} with no downloadable media.")
    print("Titles, descriptions and source links for every pin are in each folder's pins.jsonl.")


def main():
    p = argparse.ArgumentParser(
        prog="pinterest_backup.py",
        description="Back up your saved Pinterest pins (images/videos + metadata) to local storage.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python pinterest_backup.py auth --app-id 12345 --app-secret abcde\n"
            "  python pinterest_backup.py boards\n"
            "  python pinterest_backup.py download --out ~/PinterestBackup\n"
            "  python pinterest_backup.py download --board Recipes --board 'Home ideas'\n"
        ),
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("auth", help="one-time OAuth authorization (opens your browser)")
    a.add_argument("--app-id", help="app ID from developers.pinterest.com")
    a.add_argument("--app-secret", help="app secret from developers.pinterest.com")
    a.add_argument("--port", type=int, default=8085, help="local port for the OAuth redirect (default 8085)")
    a.set_defaults(fn=cmd_auth)

    b = sub.add_parser("boards", help="list your boards (including secret ones)")
    b.add_argument("--token", help="use a ready-made access token instead of the saved config")
    b.set_defaults(fn=cmd_boards)

    d = sub.add_parser("download", help="download pins to disk (safe to re-run; skips existing files)")
    d.add_argument("--out", default="pinterest-backup", help="output directory (default ./pinterest-backup)")
    d.add_argument("--board", action="append",
                   help="board name or ID; repeat for several boards (default: all boards)")
    d.add_argument("--max-pins", type=int, default=0, help="stop after N pins per board (handy for a test run)")
    d.add_argument("--token", help="use a ready-made access token instead of the saved config")
    d.set_defaults(fn=cmd_download)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
