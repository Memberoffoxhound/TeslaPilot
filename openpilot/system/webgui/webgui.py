# TeslaPilot device web GUI: stats and screenshots. Stdlib only.
# Plain HTTP, no auth: anyone on the same network can use it. Defaults to 0.0.0.0:8089
# (WEBGUI_HOST/WEBGUI_PORT). Reads car state; requests UI captures through files, not params.
from __future__ import annotations

import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

STATIC = Path(__file__).parent / "static" / "index.html"
FONT_DIR = Path(__file__).parents[2] / "selfdrive/assets/fonts"
FONTS = ("TESLA.ttf", "Inter-SemiBold.ttf")  # wordmark fonts
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MAX_BODY = 4096
CSP = ("default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; "
       + "connect-src 'self'; frame-ancestors 'none'")


def safe_file(d: Path, name: str) -> Path | None:
  if not NAME_RE.match(name or "") or not name.endswith(".png"):
    return None
  f = d / name
  if f.is_symlink() or f.resolve().parent != d.resolve() or not f.is_file():
    return None
  return f


def list_files(d: Path) -> list[dict]:
  try:
    fs = [f for f in d.iterdir() if f.suffix == ".png" and f.is_file() and not f.is_symlink()]
  except OSError:
    return []
  return [{"name": f.name, "size": (st := f.stat()).st_size, "mtime": int(st.st_mtime)} for f in sorted(fs, key=lambda f: f.name, reverse=True)[:500]]


class App:
  def __init__(self, data: Path, mock: bool = False):
    self.data, self.mock = data, mock
    self.shots, self.shot_req = data / "media/0/screenshots", data / "screenshot_request"

  def stats(self) -> dict:
    from openpilot.system.webgui import stats
    return stats.mock() if self.mock else stats.collect(str(self.data))

  def capture(self, wait_s: float = 3.0) -> dict:
    self.shots.mkdir(parents=True, exist_ok=True)
    before = {f["name"] for f in list_files(self.shots)}
    self.shot_req.write_text("1")
    t = time.monotonic() + wait_s
    while time.monotonic() < t:
      new = [f["name"] for f in list_files(self.shots) if f["name"] not in before]
      if new:
        return {"ok": True, "name": new[0]}
      time.sleep(0.15)
    return {"ok": True, "pending": True}  # screen may be off; UI takes it on next rendered frame

  def delete(self, name: str) -> tuple[int, dict]:
    f = safe_file(self.shots, name)
    if f is None:
      return 404, {"error": "not found"}
    f.unlink()
    return 200, {"ok": True}


class Handler(BaseHTTPRequestHandler):
  server_version = "TeslaPilotGUI"
  protocol_version = "HTTP/1.1"
  timeout = 10  # a stalled client can't hold a thread forever
  app: App

  def log_message(self, fmt, *args):
    pass

  def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
    self.send_response(code)
    for k, v in {"Content-Type": ctype, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                 "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                 **(extra or {})}.items():
      self.send_header(k, v)
    self.end_headers()
    if self.command != "HEAD":
      self.wfile.write(body)

  def _json(self, code: int, obj, extra=None):
    self._send(code, json.dumps(obj).encode(), "application/json", extra)

  def _route(self) -> tuple[str, list[str]]:
    path = unquote(urlparse(self.path).path)
    return path, [p for p in path.split("/") if p]

  def do_GET(self):
    path, parts = self._route()
    a = self.app
    if path in ("/", "/index.html"):
      return self._send(200, STATIC.read_bytes(), "text/html; charset=utf-8", {"Content-Security-Policy": CSP})
    if len(parts) == 2 and parts[0] == "font" and parts[1] in FONTS:
      return self._send(200, (FONT_DIR / parts[1]).read_bytes(), "font/ttf", {"Cache-Control": "public, max-age=86400"})
    if path == "/api/stats":
      return self._json(200, a.stats())
    if path == "/api/shots":
      return self._json(200, {"items": list_files(a.shots)})
    if len(parts) == 3 and parts[0] == "media" and parts[1] == "shots":
      f = safe_file(a.shots, parts[2])
      return self._file(f, "image/png") if f else self._json(404, {"error": "not found"})
    self._json(404, {"error": "not found"})

  do_HEAD = do_GET

  def _file(self, f: Path, ctype: str):
    disp = "attachment" if "dl=1" in self.path else "inline"
    self._send(200, f.read_bytes(), ctype, {"Content-Disposition": f'{disp}; filename="{f.name}"', "Cache-Control": "private, max-age=60"})

  def do_POST(self):
    path, _ = self._route()
    try:
      n = int(self.headers.get("Content-Length") or 0)
    except ValueError:
      n = -1
    if not 0 <= n <= MAX_BODY:
      self.close_connection = True  # unread body would desync keep-alive
      return self._json(413 if n > MAX_BODY else 400, {"error": "bad body"}, {"Connection": "close"})
    try:
      self.rfile.read(n)
    except TimeoutError:
      self.close_connection = True
      return
    if not (self.headers.get("Content-Type") or "").startswith("application/json"):
      return self._json(415, {"error": "json only"})  # not auth: forces a CORS preflight, so other sites can't POST here
    if path == "/api/shots":
      return self._json(200, self.app.capture())
    self._json(404, {"error": "not found"})

  def do_DELETE(self):
    _, parts = self._route()
    if len(parts) == 3 and parts[:2] == ["api", "shots"]:
      return self._json(*self.app.delete(parts[2]))
    self._json(404, {"error": "not found"})


def make_server(app: App, host: str, port: int) -> ThreadingHTTPServer:
  Handler.app = app
  srv = ThreadingHTTPServer((host, port), Handler)
  srv.daemon_threads = True
  return srv


def serve(app: App, host: str, port: int, retry_s: float = 5.0) -> ThreadingHTTPServer:
  while True:  # port busy (old instance in TIME_WAIT is fine: allow_reuse_address) -> wait, don't die
    try:
      return make_server(app, host, port)
    except OSError as e:
      print(f"webgui: bind {host}:{port} failed ({e}), retrying", flush=True)
      time.sleep(retry_s)


def main():
  data = Path(os.getenv("WEBGUI_DATA", "/data"))
  host, port = os.getenv("WEBGUI_HOST", "0.0.0.0"), int(os.getenv("WEBGUI_PORT", "8089"))
  app = App(data, mock=os.getenv("WEBGUI_MOCK") == "1")
  try:
    app.shots.mkdir(parents=True, exist_ok=True)
  except OSError as e:
    print(f"webgui: can't create {app.shots} ({e})", flush=True)
  srv = serve(app, host, port)
  print(f"webgui on http://{host}:{port}  (no auth, LAN-visible, plain HTTP)", flush=True)
  srv.serve_forever()


if __name__ == "__main__":
  main()
