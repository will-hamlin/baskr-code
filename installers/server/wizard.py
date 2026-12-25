"""Local web wizard for the baskr Server installer.

Serves one page on 127.0.0.1 and drives the functions in server_installer.py.
Standard library only.

The page can start containers and shows credentials, so four checks guard it:

- The socket binds to loopback.
- The Host header must name loopback. A website that rebinds its DNS name to
  127.0.0.1 still sends its own name.
- Every API request must carry the launch code. Only the terminal shows it, so
  other accounts and programs on this computer cannot use the open port. The
  URL carries it in the fragment, which browsers do not send, and the page
  itself never contains it.
- Every POST must also carry a token that only the served page contains.

Credentials stay in memory for a limited time after an installation. Then the
wizard clears them and closes.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import threading
import time
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import server_installer as installer

MAX_BODY = 64 * 1024
LOG_LINES = 500
RESULT_TTL_SECONDS = 600.0
_LOOPBACK_HOST = re.compile(r"(127\.0\.0\.1|localhost|\[::1\])(:\d{1,5})?", re.I)

# Which wizard step shows each field. Step 1 (checks) and 5 (install) have none.
STEP_FIELDS = {
    2: ("server_name", "deploy_mode", "bind_host", "port", "public_server_url", "cors_allowed_origins",
        "enable_caddy_tls"),
    3: ("embedding_provider", "anthropic_api_key", "openai_api_key", "contact_email"),
    4: ("auth_mode", "operator_name", "operator_contact"),
}

# The app's own fonts and mark, read from the web client when it is present.
_PUBLIC = installer.REPO_ROOT / "frontend" / "user-platform" / "public"
ASSETS = {
    "/assets/source-sans-3.woff2": (_PUBLIC / "academic/fonts/source-sans-3-latin-wght-normal.woff2", "font/woff2"),
    "/assets/archivo-bold.ttf": (_PUBLIC / "academic/fonts/archivo-bold.ttf", "font/ttf"),
    "/assets/shark.png": (_PUBLIC / "shark-logo-white.png", "image/png"),
    "/assets/favicon.svg": (_PUBLIC / "favicon.svg", "image/svg+xml"),
}


def demo_checks(port: int) -> list[dict[str, Any]]:
    details = (
        ("docker_cli", "Docker", "The docker command is installed."),
        ("docker_compose", "Docker Compose v2", "Compose 2.39.2 is installed."),
        ("docker_daemon", "Docker is running", "Docker is running."),
        ("docker_engine", "Docker Engine version", "Docker Engine 28.3.2 is running."),
        ("port", f"Port {port}", f"Port {port} is free."),
        ("files", "Installer files", "All installer files are present."),
        ("existing_env", "Earlier installation", "No earlier installation was found."),
    )
    return [{"id": i, "label": label, "ok": True, "severity": "ok", "detail": detail, "remedy": ""}
            for i, label, detail in details]


class Job:
    """The one install this wizard may run, updated from a worker thread.

    A successful result holds credentials. It is cleared after
    ``result_ttl_seconds``, and ``on_expire`` is called.
    """

    def __init__(self, result_ttl_seconds: float = RESULT_TTL_SECONDS,
                 on_expire: Callable[[], None] = lambda: None) -> None:
        self._lock = threading.Lock()
        self._ttl = result_ttl_seconds
        self._on_expire = on_expire
        self._timer: threading.Timer | None = None
        self._deadline = 0.0
        self.expired = False
        self._state = "idle"
        self._steps: list[dict[str, str]] = []
        self._log: list[str] = []
        self._error: str | None = None
        self._result: dict[str, Any] | None = None

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"state": self._state, "steps": [dict(step) for step in self._steps], "log": list(self._log),
                    "error": self._error, "result": self._result,
                    "expires_in": max(0.0, self._deadline - time.monotonic()) if self._result else None}

    def start(self, cfg: installer.ServerConfig, **options: Any) -> bool:
        """Start installing. Returns False while running, after success, or once closed."""
        with self._lock:
            if self._state in ("running", "succeeded", "closed"):
                return False
            self._state = "running"
            self._steps = [{**step, "status": "pending"} for step in installer.install_steps(cfg)]
            self._log, self._error, self._result = [], None, None
        threading.Thread(target=self._run, args=(cfg, options), daemon=True, name="install").start()
        return True

    def _run(self, cfg: installer.ServerConfig, options: dict[str, Any]) -> None:
        try:
            result = installer.run_install(cfg, progress=self._progress, **options)
        except (installer.InstallError, installer.ConfigError) as exc:
            self._finish("failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001 - the page must learn that the worker died
            self._finish("failed", error=f"Unexpected error ({type(exc).__name__}). Run the installer with --cli for details.")
        else:
            self._finish("succeeded", result=result)

    def _finish(self, state: str, error: str | None = None, result: dict[str, Any] | None = None) -> None:
        with self._lock:
            if self._state != "running":
                return  # Closed in the meantime: keep no credentials.
            self._state, self._error, self._result = state, error, result
            if state == "succeeded":
                self._deadline = time.monotonic() + self._ttl
                self._timer = threading.Timer(self._ttl, self._expire)
                self._timer.daemon = True
                self._timer.start()

    def _expire(self) -> None:
        with self._lock:
            if self._state != "succeeded":
                return
            self.expired = True
        self.close()
        self._on_expire()

    def close(self, force: bool = False) -> bool:
        """Forget the credentials and refuse further work.

        Returns False, changing nothing, while an install runs, unless forced.
        """
        with self._lock:
            if self._state == "running" and not force:
                return False
            self._state, self._error, self._result = "closed", None, None
            self._steps, self._log = [], []
            if self._timer:
                self._timer.cancel()
            return True

    def _progress(self, kind: str, value: Any) -> None:
        with self._lock:
            if kind == "log":
                self._log = [*self._log[1 - LOG_LINES:], value]
                return
            step_id, status, label = value
            for step in self._steps:
                if step["id"] == step_id:
                    step["status"] = status
                    return
            # Only the HTTPS reload is decided during the install itself. It
            # runs right after the services start.
            done = sum(step["status"] == "done" for step in self._steps)
            self._steps.insert(done, {"id": step_id, "label": label, "status": status})


class WizardServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, address reuse would let another program share this port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, port: int = 0, *, demo: bool = False, output_dir: str | Path | None = None,
                 repo_root: str | Path = installer.REPO_ROOT,
                 result_ttl_seconds: float = RESULT_TTL_SECONDS) -> None:
        self.demo = demo
        self.output_dir = output_dir
        self.repo_root = repo_root
        self.token = secrets.token_urlsafe(32)
        self.launch_secret = secrets.token_urlsafe(32)
        self.job = Job(result_ttl_seconds, on_expire=self.shutdown)
        super().__init__(("127.0.0.1", port), Handler)

    def server_bind(self) -> None:
        # HTTPServer.server_bind also does a reverse DNS lookup, which can hang.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def server_close(self) -> None:
        super().server_close()
        self.job.close(force=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/"

    @property
    def launch_url(self) -> str:
        return f"{self.url}#launch={self.launch_secret}"

    @property
    def env_path(self) -> Path:
        return Path(self.output_dir or self.repo_root) / installer.ENV_FILE


class Handler(BaseHTTPRequestHandler):
    server: WizardServer
    server_version = "baskr-installer"
    sys_version = ""
    timeout = 30

    def log_message(self, *args: Any) -> None:
        """Stay quiet: the terminal shows only the wizard address."""

    # --- responses

    def _send(self, status: int, body: bytes, content_type: str, csp: str = "default-src 'none'") -> None:
        self.send_response(status)
        for name, value in (
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Content-Security-Policy", f"{csp}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
            ("X-Frame-Options", "DENY"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("Cross-Origin-Resource-Policy", "same-origin"),
            ("Cache-Control", "no-store"),
        ):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json")

    def _local_host(self) -> bool:
        hosts = self.headers.get_all("Host") or []
        if len(hosts) == 1 and _LOOPBACK_HOST.fullmatch(hosts[0].strip()):
            return True
        self._json(403, {"ok": False, "error": "Open the installer at its 127.0.0.1 address."})
        return False

    def _header_matches(self, name: str, expected: str) -> bool:
        sent = self.headers.get(name, "")
        return hmac.compare_digest(sent.encode("utf-8", "replace"), expected.encode())

    def _launched(self) -> bool:
        if self._header_matches("X-Wizard-Launch", self.server.launch_secret):
            return True
        self._json(403, {"ok": False, "error": "The launch code is missing or does not match. "
                                               "Copy it from the terminal that runs the installer."})
        return False

    # --- routes

    def do_GET(self) -> None:
        if not self._local_host():
            return
        url = urlsplit(self.path)
        if url.path.startswith("/api/") and not self._launched():
            return
        if url.path == "/":
            nonce = secrets.token_urlsafe(16)
            self._send(200, render_page(self.server.token, nonce, self.server.demo).encode(), "text/html; charset=utf-8",
                       f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                       "font-src 'self'; img-src 'self'; connect-src 'self'")
        elif url.path == "/api/wizard/preflight":
            value = parse_qs(url.query).get("port", ["8000"])[0]
            port = int(value) if re.fullmatch(r"[0-9]{4,5}", value) and 1024 <= int(value) <= 65535 else 8000
            checks = demo_checks(port) if self.server.demo else installer.check_preflight(
                port, self.server.repo_root, self.server.env_path)
            self._json(200, {"ok": not installer.blocking(checks), "demo": self.server.demo, "checks": checks})
        elif url.path == "/api/wizard/status":
            self._json(200, self.server.job.snapshot())
        elif url.path in ASSETS and ASSETS[url.path][0].is_file():
            path, content_type = ASSETS[url.path]
            # The favicon embeds its own style and image.
            self._send(200, path.read_bytes(), content_type, "default-src 'none'; style-src 'unsafe-inline'; img-src data:")
        else:
            self._json(404, {"ok": False, "error": "Not found."})

    def do_POST(self) -> None:
        # Read the body before any refusal. Closing a socket with unread data
        # can reset the connection before the client sees the answer.
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,9}", length) or int(length) > MAX_BODY:
            self._json(413 if length.isdigit() else 411, {"ok": False, "error": "The request body is missing or too large."})
            return
        body = self.rfile.read(int(length))
        if not self._local_host() or not self._launched():
            return
        if not self._header_matches("X-Wizard-Token", self.server.token):
            self._json(403, {"ok": False, "error": "This page has expired. Reload the installer."})
            return
        route = {
            "/api/wizard/validate": self._validate,
            "/api/wizard/install": self._install,
            "/api/wizard/shutdown": self._shutdown,
        }.get(urlsplit(self.path).path)
        if route is None:
            self._json(404, {"ok": False, "error": "Not found."})
            return
        try:
            data = json.loads(body or b"{}")
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            self._json(400, {"ok": False, "error": "Send a JSON object.", "errors": {}})
            return
        route(data)

    def _validate(self, data: dict[str, Any]) -> None:
        """Check the whole configuration, or only the fields of ``step``."""
        step = data.get("step")
        errors: dict[str, str] = {}
        cfg = None
        try:
            cfg = installer.config_from_mapping(data)
            cfg = installer.validate_config(cfg)
        except installer.ConfigError as exc:
            errors = exc.errors
        # Report a busy port here, while the form is still open. A rerun is
        # expected to find its own server on the port.
        if (cfg and 1024 <= cfg.port <= 65535 and not self.server.demo and not self.server.env_path.is_file()
                and not installer.port_available(cfg.port)):
            errors["port"] = f"Port {cfg.port} is in use on this computer. Choose another."
        if cfg and cfg.auth_mode == "local_open" and step in (None, 4) and not self.server.demo:
            engine = next(check for check in installer.check_preflight(cfg.port, self.server.repo_root, self.server.env_path)
                          if check["id"] == "docker_engine")
            if not engine["ok"]:
                errors.setdefault("auth_mode", f"{engine['detail']} {engine['remedy']}")
        if isinstance(step, int) and step in STEP_FIELDS:
            errors = {name: message for name, message in errors.items() if name in STEP_FIELDS[step]}
        if errors:
            self._json(400, {"ok": False, "errors": errors})
            return
        self._json(200, {"ok": True, "config": installer.public_config(cfg), "summary": installer.security_summary(cfg)}
                   if cfg else {"ok": True})

    def _install(self, data: dict[str, Any]) -> None:
        try:
            cfg = installer.validate_config(installer.config_from_mapping(data))
        except installer.ConfigError as exc:
            self._json(400, {"ok": False, "errors": exc.errors})
            return
        started = self.server.job.start(cfg, repo_root=self.server.repo_root, output_dir=self.server.output_dir,
                                        demo=self.server.demo)
        if started:
            self._json(202, {"ok": True})
        else:
            self._json(409, {"ok": False, "error": "This installer has already started an installation."})

    def _shutdown(self, data: dict[str, Any]) -> None:
        if not self.server.job.close():
            self._json(409, {"ok": False, "error": "Wait for the installation to finish."})
            return
        self._json(200, {"ok": True})
        # shutdown() waits for the serving loop, so it needs its own thread.
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def serve(port: int = 0, open_browser: bool = True, demo: bool = False,
          output_dir: str | Path | None = None, repo_root: str | Path = installer.REPO_ROOT,
          result_ttl_seconds: float = RESULT_TTL_SECONDS) -> int:
    try:
        server = WizardServer(port, demo=demo, output_dir=output_dir, repo_root=repo_root,
                              result_ttl_seconds=result_ttl_seconds)
    except OSError as exc:
        raise SystemExit(f"Could not open port {port} for the setup wizard: {exc.strerror}. Choose another --port.")
    with server:
        print(f"baskr Server installer{' (demo)' if demo else ''}: {server.launch_url}", flush=True)
        print(f"Launch code, if the page asks for it: {server.launch_secret}", flush=True)
        print("Keep both private, and keep this window open until you finish. Press Ctrl+C to stop.", flush=True)
        if open_browser:
            webbrowser.open(server.launch_url)
        try:
            server.serve_forever(poll_interval=0.1)
        except KeyboardInterrupt:
            print("\nStopped.")
            return 130 if server.job.state == "running" else 0
    if server.job.expired:
        print(f"The credentials were cleared {result_ttl_seconds / 60:g} minutes after the installation.")
    print("Installer closed.", flush=True)
    return 0


def render_page(token: str, nonce: str, demo: bool) -> str:
    has_shark = ASSETS["/assets/shark.png"][0].is_file()
    has_icon = ASSETS["/assets/favicon.svg"][0].is_file()
    return (PAGE
            .replace("%SHARK%", '<img src="/assets/shark.png" alt="">' if has_shark else "")
            .replace("%ICON%", "/assets/favicon.svg" if has_icon else "data:,")
            .replace("%DEMO%", '<span class="demo-pill">Demo preview</span>' if demo else "")
            .replace("%NONCE%", nonce)
            .replace("%TOKEN%", token))


# --- page ------------------------------------------------------------------
# Same style as the signed-in app: paper ground, Source Sans 3 for the
# interface, Georgia for what is read, ruled rows, and the navy brand.

PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="wizard-token" content="%TOKEN%">
<title>baskr Server installer</title>
<link rel="icon" href="%ICON%">
<style nonce="%NONCE%">
@font-face { font-family: "Source Sans 3"; font-weight: 200 900; font-display: swap; src: url("/assets/source-sans-3.woff2") format("woff2"); }
@font-face { font-family: "Archivo"; font-weight: 700; font-display: swap; src: url("/assets/archivo-bold.ttf") format("truetype"); }
:root {
  --paper: #faf9f6; --band: #f1f2f0; --ink: #252723; --navy: #203b55; --muted: #5f6559; --rule: #8b9083;
  --line: #d7d9d0; --edge: #a7ad9d; --ok: #3d5a35; --warn: #75520f; --bad: #8c2f25;
  --sans: "Source Sans 3", "Segoe UI", system-ui, sans-serif; --serif: Georgia, "Times New Roman", serif;
}
* { box-sizing: border-box; }
html { scrollbar-gutter: stable; }
body { margin: 0; background: var(--paper); color: var(--ink); font: 16px/1.6 var(--sans); font-synthesis: none; }
h1, h2, h3, p, ol, ul, dl, dd, fieldset, legend { margin: 0; padding: 0; }
ol, ul { list-style: none; }
fieldset { border: 0; min-width: 0; }
button, input { font: inherit; color: inherit; }
[hidden] { display: none !important; }
:is(button, input, a, summary):focus-visible { outline: 2px solid #343b2d; outline-offset: 3px; }

.masthead { background: var(--band); }
.wrap { width: min(100% - 40px, 1120px); margin-inline: auto; }
.masthead .wrap { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 18px; min-height: 92px; }
.brand { display: inline-flex; align-items: center; gap: 10px; color: var(--navy); font: 700 38px/1.3 "Archivo", Arial, sans-serif; letter-spacing: -1.3px; }
.brand img { width: 62px; height: 48px; object-fit: contain; filter: brightness(0) saturate(100%) invert(19%) sepia(22%) saturate(1374%) hue-rotate(169deg) brightness(94%) contrast(91%); }
.product { padding-top: 8px; color: var(--muted); font-size: 17px; }
.demo-pill { margin-left: auto; padding: 3px 10px; border: 1px solid var(--edge); border-radius: 99px; color: var(--muted); font-size: 13px; }

.layout { display: grid; grid-template-columns: 208px minmax(0, 700px); gap: 72px; padding-block: 52px 96px; }
.steps { counter-reset: step; align-self: start; position: sticky; top: 32px; border-top: 1px solid var(--rule); }
.steps li { counter-increment: step; display: flex; gap: 12px; padding: 11px 0; border-bottom: 1px solid var(--line); color: var(--muted); font-size: 15px; line-height: 1.4; }
.steps li::before { content: counter(step); width: 14px; font-variant-numeric: tabular-nums; }
.steps li.done::before { content: "\2713"; color: var(--ok); }
.steps li[aria-current] { color: var(--navy); font-weight: 600; }

h1 { font: 400 36px/1.2 var(--serif); letter-spacing: -.02em; text-wrap: balance; }
h1:focus { outline: none; }
h2 { font: 400 22px/1.35 var(--serif); }
.lead { max-width: 62ch; margin-top: 14px; color: #3f4439; font: 17px/1.65 var(--serif); }
.block { margin-top: 36px; }
.note { color: var(--muted); font-size: 14px; line-height: 1.5; }
code { font: 13px/1.5 ui-monospace, Consolas, Menlo, monospace; overflow-wrap: anywhere; }

.rows { margin-top: 28px; border-top: 1px solid var(--rule); }
.rows > li { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 2px 20px; padding: 14px 0; border-bottom: 1px solid var(--line); }
.rows strong { font-weight: 600; }
.rows p { grid-column: 1; color: var(--muted); font-size: 15px; line-height: 1.5; }
.rows .remedy { color: var(--ink); }
.badge { grid-column: 2; grid-row: 1; align-self: start; padding: 3px 8px; font-size: 13px; line-height: 1.3; font-weight: 600; white-space: nowrap; background: #e9eee4; color: var(--ok); }
.badge[data-level="warning"] { background: #f5ecd2; color: var(--warn); }
.badge[data-level="error"] { background: #f6e2dd; color: var(--bad); }
.badge[data-level="pending"] { background: var(--band); color: var(--muted); }
.badge[data-level="running"] { background: #e3eaf0; color: var(--navy); }

.field { margin-top: 26px; }
.field > label, legend { display: block; font-weight: 600; }
.field .note { margin-top: 2px; }
.field input { width: 100%; margin-top: 8px; padding: 10px 12px; border: 1px solid var(--edge); border-radius: 0; background: #fff; }
.field input.short { max-width: 160px; }
.field input[aria-invalid="true"] { border-color: var(--bad); box-shadow: inset 0 0 0 1px var(--bad); }
.error { margin-top: 6px; color: var(--bad); font-size: 15px; line-height: 1.45; }
.secret { display: flex; gap: 8px; margin-top: 8px; }
.secret input { margin-top: 0; min-width: 0; }

.choices { display: grid; gap: 8px; margin-top: 10px; }
.choice { display: grid; grid-template-columns: 18px minmax(0, 1fr); gap: 0 12px; padding: 13px 16px; border: 1px solid var(--line); cursor: pointer; }
.choice:hover { border-color: var(--rule); }
.choice input { width: 17px; height: 17px; margin: 4px 0 0; accent-color: var(--navy); }
.choice span { grid-column: 2; color: var(--muted); font-size: 15px; line-height: 1.5; }
.choice b { font-weight: 600; }
.choice:has(input:checked) { border-color: var(--navy); background: var(--band); box-shadow: inset 3px 0 0 var(--navy); }
.choice:has(input:disabled) { cursor: not-allowed; border-style: dashed; }
.choice:has(input:disabled) b { color: var(--muted); font-weight: 400; }

.actions { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-top: 40px; }
.button { min-height: 44px; padding: 0 20px; border: 1px solid var(--edge); border-radius: 0; background: transparent; color: #2d3328; font-size: 15px; cursor: pointer; white-space: nowrap; }
.button:hover:not(:disabled) { border-color: var(--navy); color: var(--navy); }
.button.primary { border-color: var(--navy); background: var(--navy); color: #fff; }
.button.primary:hover:not(:disabled) { background: #294c6d; color: #fff; }
.button:disabled { opacity: .5; cursor: not-allowed; }
.button.small { min-height: 34px; padding: 0 12px; font-size: 14px; }

.summary { margin-top: 12px; border-top: 1px solid var(--rule); }
.summary li { display: grid; grid-template-columns: 20px minmax(0, 1fr); gap: 10px; padding: 10px 0; border-bottom: 1px solid var(--line); font-size: 15px; line-height: 1.5; }
.summary li::before { content: "\2713"; color: var(--ok); font-weight: 700; }
.summary li[data-level="warning"]::before { content: "!"; padding-left: 4px; color: var(--warn); }
.summary li[data-level="warning"] { color: var(--warn); }

.alert { margin-top: 28px; padding: 14px 18px; border-left: 3px solid var(--bad); background: #f6e2dd; overflow-wrap: anywhere; }
.log { margin-top: 20px; }
.log summary { cursor: pointer; color: var(--muted); font-size: 15px; }
.log pre { max-height: 260px; margin: 10px 0 0; padding: 14px 16px; overflow: auto; background: var(--band); font: 13px/1.6 ui-monospace, Consolas, Menlo, monospace; white-space: pre-wrap; overflow-wrap: anywhere; }

.card { margin-top: 32px; border: 1px solid var(--rule); border-top: 4px solid var(--navy); background: #fff; }
.card header { padding: 20px 24px 16px; }
.card header h2 { font-size: 26px; overflow-wrap: anywhere; }
.card dl > div { display: grid; grid-template-columns: 132px minmax(0, 1fr) auto; align-items: center; gap: 4px 16px; min-height: 58px; padding: 10px 24px; border-top: 1px solid var(--line); }
.card dt { color: var(--muted); font-size: 15px; }
.card .buttons { display: flex; gap: 8px; }
.card footer { padding: 14px 24px; border-top: 1px solid var(--line); background: var(--band); font-size: 15px; line-height: 1.5; }
.sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.next { margin-top: 12px; padding-left: 20px; list-style: disc; }
.next li { padding: 4px 0 4px 4px; max-width: 64ch; }

@media (max-width: 820px) {
  .layout { grid-template-columns: minmax(0, 1fr); gap: 32px; padding-top: 24px; }
  .steps { position: static; display: flex; border: 0; gap: 6px; }
  .steps li { flex: 1; padding: 8px 0 0; border: 0; border-top: 3px solid var(--line); font-size: 14px; }
  .steps li.done { border-color: var(--rule); }
  .steps li[aria-current] { flex: 3; border-color: var(--navy); }
  .steps li:not([aria-current]) span { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  h1 { font-size: 30px; }
}
@media (max-width: 560px) {
  .card dl > div { grid-template-columns: minmax(0, 1fr); padding-inline: 18px; }
  .card header, .card footer { padding-inline: 18px; }
}
</style>
</head>
<body>
<header class="masthead"><div class="wrap">
  <span class="brand">%SHARK%<span>baskr</span></span>
  <span class="product">Server installer</span>
  %DEMO%
</div></header>

<div class="wrap layout">
<ol class="steps" id="steps" aria-label="Setup steps">
  <li aria-current="step"><span>Check</span></li><li><span>Server and network</span></li><li><span>AI providers</span></li>
  <li><span>Security</span></li><li><span>Install and connect</span></li>
</ol>

<main>
<noscript><p>The installer needs JavaScript. You can also run it in a terminal with <code>--cli</code>.</p></noscript>

<form data-step="unlock" id="unlock" novalidate hidden>
  <h1 tabindex="-1">Enter the launch code</h1>
  <p class="lead">This keeps other people and programs on this computer out of the installer. The code is printed in the terminal window that runs it.</p>
  <div class="field"><label for="launch_code">Launch code</label>
    <p class="note">You can also paste the whole address from the terminal.</p>
    <input id="launch_code" autocomplete="off" spellcheck="false" aria-describedby="unlock-error">
    <p class="error" id="unlock-error" role="alert"></p></div>
  <div class="actions"><button class="button primary">Continue</button></div>
</form>

<section data-step="1">
  <h1 tabindex="-1">Check this computer</h1>
  <p class="lead">baskr Server runs in Docker. These checks confirm that everything it needs is in place. Nothing has been changed yet.</p>
  <ul class="rows" id="checks" aria-live="polite"></ul>
  <div class="actions">
    <button class="button primary" id="to-2" disabled>Continue</button>
    <button class="button" id="recheck">Recheck</button>
    <p class="note" id="check-note" role="status"></p>
  </div>
</section>

<form data-step="2" novalidate hidden>
  <h1 tabindex="-1">Name the server and choose who can reach it</h1>
  <p class="lead">The server collects and screens papers. People connect to it from the desktop app or a web client.</p>
  <div class="field"><label for="server_name">Server name</label>
    <p class="note">Shown to people when they connect.</p>
    <input id="server_name" name="server_name" value="baskr Server" maxlength="120" autocomplete="off"></div>
  <fieldset class="field" id="deploy_mode"><legend>Who can reach it</legend><div class="choices">
    <label class="choice"><input type="radio" name="deploy_mode" value="local" checked><b>Local (this computer only)</b>
      <span>Listens on 127.0.0.1. Other devices cannot connect.</span></label>
    <label class="choice"><input type="radio" name="deploy_mode" value="lan"><b>LAN / Tailscale</b>
      <span>Devices on your private network can connect with a token or an invite code.</span></label>
    <label class="choice"><input type="radio" name="deploy_mode" value="public_https"><b>Public HTTPS domain</b>
      <span>People anywhere can connect over HTTPS with a token or an invite code.</span></label>
  </div></fieldset>
  <fieldset class="field" id="enable_caddy_tls" data-mode="public_https"><legend>HTTPS certificate</legend><div class="choices">
    <label class="choice"><input type="checkbox" name="enable_caddy_tls" checked><b>Set up HTTPS automatically with Caddy</b>
      <span>Your domain must point at this computer, and ports 80 and 443 must be reachable from the internet. Turn this off if you run your own reverse proxy.</span></label>
  </div></fieldset>
  <div class="field"><label for="port">Port</label>
    <input class="short" id="port" name="port" value="8000" inputmode="numeric" maxlength="5" autocomplete="off"></div>
  <div class="field" data-mode="lan"><label for="bind_host">Listen address</label>
    <p class="note">0.0.0.0 accepts connections on every network. Enter this computer's Tailscale address to accept Tailscale only.</p>
    <input id="bind_host" name="bind_host" value="0.0.0.0" autocomplete="off"></div>
  <div class="field"><label for="public_server_url">Server URL</label>
    <p class="note" id="url-note"></p>
    <input id="public_server_url" name="public_server_url" type="url" autocomplete="off" spellcheck="false"></div>
  <div class="field"><label for="cors_allowed_origins">Web client addresses (optional)</label>
    <p class="note">Separate several with commas. Include http://127.0.0.1:4173 if you use the local web client launcher. The desktop app does not need an entry here.</p>
    <input id="cors_allowed_origins" name="cors_allowed_origins" placeholder="https://app.example.org, http://127.0.0.1:4173" autocomplete="off" spellcheck="false"></div>
  <div class="actions"><button class="button primary">Continue</button><button class="button" type="button" data-back>Back</button></div>
</form>

<form data-step="3" novalidate hidden>
  <h1 tabindex="-1">Connect AI providers</h1>
  <p class="lead">Embeddings find papers close to each research context. Claude then reads the close ones and explains why they matter.</p>
  <fieldset class="field" id="embedding_provider"><legend>Embeddings</legend><div class="choices">
    <label class="choice"><input type="radio" name="embedding_provider" value="ollama" checked><b>Local Ollama (nomic-embed-text, free)</b>
      <span>Runs on this computer. The installer downloads the model.</span></label>
    <label class="choice"><input type="radio" name="embedding_provider" value="openai"><b>OpenAI (text-embedding-3-small)</b>
      <span>Needs an OpenAI API key. Paper text and research context are sent to OpenAI.</span></label>
  </div></fieldset>
  <div class="field"><label for="anthropic_api_key">Anthropic API key</label>
    <p class="note">Anthropic bills this key for reading papers. It is saved on this computer only.</p>
    <div class="secret"><input id="anthropic_api_key" name="anthropic_api_key" type="password" autocomplete="off" spellcheck="false">
      <button class="button" type="button" data-reveal="anthropic_api_key" aria-pressed="false">Show</button></div></div>
  <div class="field" id="openai-field" hidden><label for="openai_api_key">OpenAI API key</label>
    <div class="secret"><input id="openai_api_key" name="openai_api_key" type="password" autocomplete="off" spellcheck="false">
      <button class="button" type="button" data-reveal="openai_api_key" aria-pressed="false">Show</button></div></div>
  <div class="field"><label for="contact_email">Contact email (optional)</label>
    <p class="note">Sent with requests to PubMed, arXiv, OpenAlex, and other sources, so they can reach you before limiting access.</p>
    <input id="contact_email" name="contact_email" type="email" autocomplete="off"></div>
  <div class="actions"><button class="button primary">Continue</button><button class="button" type="button" data-back>Back</button></div>
</form>

<form data-step="4" novalidate hidden>
  <h1 tabindex="-1">Choose how people sign in</h1>
  <p class="lead">Review the protections below. Installing starts when you press the button.</p>
  <fieldset class="field" id="auth_mode"><legend>Sign-in</legend><div class="choices">
    <label class="choice"><input type="radio" name="auth_mode" value="token_and_invite" checked><b>Token and invite codes (recommended)</b>
      <span>You get an operator token. Everyone else joins with an invite code.</span></label>
    <label class="choice"><input type="radio" name="auth_mode" value="local_open"><b>Loopback single-user (127.0.0.1 only)</b>
      <span id="open-note"></span></label>
  </div></fieldset>
  <div class="field"><label for="operator_name">Operator name (optional)</label>
    <p class="note">Shown to people who use this server.</p>
    <input id="operator_name" name="operator_name" autocomplete="off"></div>
  <div class="field"><label for="operator_contact">Operator contact (optional)</label>
    <p class="note">An email address or link for questions and problems.</p>
    <input id="operator_contact" name="operator_contact" autocomplete="off"></div>
  <div class="block"><h2>Security summary</h2><ul class="summary" id="summary" aria-live="polite"></ul></div>
  <div class="actions"><button class="button primary">Install server</button><button class="button" type="button" data-back>Back</button></div>
</form>

<section data-step="5" hidden>
  <h1 tabindex="-1" id="install-title">Installing baskr Server</h1>
  <p class="lead" id="install-lead">The first installation downloads several container images. Keep this page and the terminal window open.</p>
  <div class="alert" id="install-error" role="alert" hidden></div>
  <div id="ready" hidden>
    <div class="card">
      <header><h2 id="r-name"></h2></header>
      <dl>
        <div><dt>Server URL</dt><dd><code id="r-url"></code></dd><div class="buttons"><button class="button small" data-copy="url">Copy</button></div></div>
        <div id="row-token"><dt>Operator token</dt><dd><code id="r-token"></code></dd><div class="buttons">
          <button class="button small" id="toggle-token" aria-pressed="false">Show</button><button class="button small" data-copy="token">Copy</button></div></div>
        <div id="row-invite"><dt>Invite code</dt><dd><code id="r-invite"></code></dd><div class="buttons"><button class="button small" data-copy="invite">Copy</button></div></div>
        <div><dt>Connection link</dt><dd><code id="r-link"></code></dd><div class="buttons"><button class="button small" data-copy="link">Copy</button></div></div>
      </dl>
      <footer id="card-note"></footer>
    </div>
    <div class="block"><h2>Connect to the server</h2><ul class="next" id="next"></ul></div>
  </div>
  <ol class="rows" id="progress"></ol>
  <details class="log" id="log-box"><summary>Installation log</summary><pre id="log" tabindex="0"></pre></details>
  <div class="actions">
    <button class="button primary" id="finish" hidden>Close installer</button>
    <button class="button primary" id="retry" hidden>Try again</button>
    <button class="button" id="edit" hidden>Change settings</button>
  </div>
</section>

<section data-step="closed" hidden>
  <h1 tabindex="-1">The installer is closed</h1>
  <p class="lead">You can close this tab. The credentials are no longer shown here.</p>
</section>
<p class="sr" id="announce" role="status"></p>
</main>
</div>

<script nonce="%NONCE%">
"use strict";
const $ = (id) => document.getElementById(id);
const token = document.querySelector('meta[name="wizard-token"]').content;
const forms = [...document.querySelectorAll("form:not(#unlock)")];
const picked = (name) => document.querySelector(`input[name="${name}"]:checked`)?.value;
const el = (tag, text, attrs = {}) => {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
};

/* The launch code arrives in the URL fragment, which browsers never send. Keep
   it in memory only, and take it out of the address bar and the history. */
let launch = "";
function readLaunch() {
  const code = new URLSearchParams(location.hash.slice(1)).get("launch");
  if (code === null) return false;
  history.replaceState(null, "", location.pathname + location.search);
  launch = code;
  return true;
}

async function api(path, body) {
  if (!/^[\w-]+$/.test(launch)) { lock(); return { status: 403, data: {} }; }
  const headers = { "X-Wizard-Launch": launch };
  const options = body === undefined ? { headers } :
    { method: "POST", headers: { ...headers, "Content-Type": "application/json", "X-Wizard-Token": token }, body: JSON.stringify(body) };
  try {
    const response = await fetch("/api/wizard/" + path, options);
    const data = await response.json();
    if (response.status === 403) lock(data.error);
    return { status: response.status, data };
  } catch {
    return { status: 0, data: { error: "The installer is not responding. Check that its terminal window is still open." } };
  }
}

let current = 0;
function show(step) {
  if (step !== "unlock") current = step;
  document.querySelectorAll("[data-step]").forEach((node) => { node.hidden = node.dataset.step !== String(step); });
  [...$("steps").children].forEach((item, index) => {
    item.classList.toggle("done", step === "closed" || index + 1 < step);
    if (index + 1 === step) item.setAttribute("aria-current", "step"); else item.removeAttribute("aria-current");
  });
  scrollTo(0, 0);
  document.querySelector(`[data-step="${step}"] h1`).focus({ preventScroll: true });
}

/* Launch code */
function lock(message = "") {
  if ($("unlock").hidden) show("unlock");
  $("unlock-error").textContent = message;
  $("launch_code").focus();
}
/* Return to where the page was, or join an installation already under way. */
async function resume() {
  const { status, data } = await api("status");
  if (status === 403) return;
  $("launch_code").value = $("unlock-error").textContent = "";
  if (current && current !== 5) { show(current); if (current === 1) preflight(); }
  else if (status === 200 && data.state === "closed") closed();
  else if (status === 200 && data.state !== "idle") { show(5); poll(); }
  else { show(1); preflight(); }
}
$("unlock").onsubmit = (event) => {
  event.preventDefault();
  launch = $("launch_code").value.trim().split("#launch=").pop();
  if (/^[\w-]+$/.test(launch)) resume(); else lock("Enter the launch code from the terminal.");
};
addEventListener("hashchange", () => { if (readLaunch()) resume(); });

/* Step 1 */
const BADGES = { ok: "Ready", warning: "Note", error: "Needs attention" };
async function preflight() {
  $("recheck").disabled = $("to-2").disabled = true;
  $("check-note").textContent = "Checking...";
  const port = /^\d{4,5}$/.test($("port").value) ? $("port").value : "8000";
  const { status, data } = await api("preflight?port=" + port);
  $("recheck").disabled = false;
  if (status === 403) return;
  if (status !== 200) { $("check-note").textContent = data.error; return; }
  $("checks").replaceChildren(...data.checks.map((check) => {
    const row = el("li", "", { "data-check": check.id });
    row.append(el("strong", check.label), el("span", BADGES[check.severity], { class: "badge", "data-level": check.severity }), el("p", check.detail));
    if (check.remedy) row.append(el("p", check.remedy, { class: "remedy" }));
    return row;
  }));
  // A busy port is not a blocker here: the next step lets you pick another.
  const blocked = data.checks.some((check) => check.severity === "error" && check.id !== "port");
  $("to-2").disabled = blocked;
  $("check-note").textContent = blocked ? "Fix the items above, then recheck." : "";
}
$("recheck").onclick = preflight;
$("to-2").onclick = () => show(2);

/* Steps 2 to 4 */
let urlEdited = false;
function config() {
  const mode = picked("deploy_mode");
  const text = Object.fromEntries(["server_name", "port", "public_server_url", "cors_allowed_origins", "anthropic_api_key",
    "contact_email", "operator_name", "operator_contact"].map((id) => [id, $(id).value.trim()]));
  return { ...text, deploy_mode: mode, bind_host: mode === "lan" ? $("bind_host").value.trim() : "",
    enable_caddy_tls: mode === "public_https" && document.querySelector('[name="enable_caddy_tls"]').checked,
    embedding_provider: picked("embedding_provider"), auth_mode: picked("auth_mode"),
    openai_api_key: picked("embedding_provider") === "openai" ? $("openai_api_key").value.trim() : "" };
}
const URL_HELP = {
  local: ["Filled in for you. It opens on this computer only.", ""],
  lan: ["The address other devices use for this computer, with the port.", "http://192.168.1.20:8000"],
  public_https: ["Your domain, starting with https://.", "https://baskr.example.org"],
};
function sync() {
  const mode = picked("deploy_mode");
  document.querySelectorAll("[data-mode]").forEach((node) => { node.hidden = node.dataset.mode !== mode; });
  $("url-note").textContent = URL_HELP[mode][0];
  $("public_server_url").placeholder = URL_HELP[mode][1];
  if (!urlEdited) $("public_server_url").value = mode === "local" ? "http://127.0.0.1:" + $("port").value.trim() : "";
  $("openai-field").hidden = picked("embedding_provider") !== "openai";
  const open = document.querySelector('[value="local_open"]');
  open.disabled = mode !== "local";
  if (open.disabled && open.checked) document.querySelector('[value="token_and_invite"]').checked = true;
  $("open-note").textContent = open.disabled
    ? "Not available: other devices can reach this server, so everyone must sign in. Choose Local in step 2 to use this."
    : "No sign-in. Anyone using this computer has full access.";
}
function clearErrors() {
  document.querySelectorAll(".error").forEach((node) => node.remove());
  document.querySelectorAll("[aria-invalid]").forEach((node) => { node.removeAttribute("aria-invalid"); node.removeAttribute("aria-describedby"); });
}
function showErrors(form, errors) {
  clearErrors();
  let first;
  for (const [name, message] of Object.entries(errors)) {
    const target = $(name);
    if (!target || !form.contains(target)) continue;
    const field = target.closest(".field");
    field.append(el("p", message, { class: "error", id: name + "-error" }));
    target.setAttribute("aria-describedby", name + "-error");
    const input = target.matches("input") ? target : target.querySelector("input");
    if (target === input) target.setAttribute("aria-invalid", "true");
    // Follow the page order, not the order of the reply.
    if (!first || input.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING) first = input;
  }
  first?.focus();
  return Boolean(first);
}
function formError(form, message) {
  clearErrors();
  form.querySelector(".actions").before(el("p", message, { class: "error", role: "alert" }));
}
function renderSummary(items) {
  $("summary").replaceChildren(...items.map((item) => el("li", item.text, { "data-level": item.level })));
}
async function check(form, step) {
  const { status, data } = await api("validate", { ...config(), step });
  if (status === 200) { clearErrors(); if (data.summary) renderSummary(data.summary); return true; }
  if (status === 403) return false;
  if (!showErrors(form, data.errors || {})) formError(form, data.error || "Check the values above.");
  return false;
}
document.addEventListener("change", (event) => {
  if (event.target.type === "radio" && event.target.name === "deploy_mode") urlEdited = false;
  sync();
  if (event.target.name === "auth_mode") check(forms[2], 4);
});
$("port").addEventListener("input", () => {
  // A local address always follows the port.
  if (picked("deploy_mode") === "local") urlEdited = false;
  sync();
});
$("public_server_url").addEventListener("input", (event) => { urlEdited = event.target.value !== ""; });
document.querySelectorAll("[data-reveal]").forEach((button) => {
  button.onclick = () => {
    const input = $(button.dataset.reveal);
    const reveal = input.type === "password";
    input.type = reveal ? "text" : "password";
    button.textContent = reveal ? "Hide" : "Show";
    button.setAttribute("aria-pressed", String(reveal));
  };
});
forms.forEach((form) => {
  const step = Number(form.dataset.step);
  form.querySelector("[data-back]").onclick = () => { clearErrors(); show(step - 1); if (step === 2) preflight(); };
  form.onsubmit = async (event) => {
    event.preventDefault();
    const button = form.querySelector(".primary");
    button.disabled = true;
    try {
      if (await check(form, step)) {
        if (step === 4) await install(); else show(step + 1);
      }
    } finally { button.disabled = false; }
  };
});

/* Step 5 */
let result;
const MARKS = { pending: "Waiting", running: "Working", done: "Done", failed: "Failed" };
const LEVELS = { pending: "pending", running: "running", done: "ok", failed: "error" };
async function install() {
  const { status, data } = await api("install", config());
  if (status === 403) return;
  if (status === 400) {
    const target = forms.find((form) => Object.keys(data.errors || {}).some((name) => $(name) && form.contains($(name)))) || forms[2];
    show(Number(target.dataset.step));
    if (!showErrors(target, data.errors || {})) formError(target, data.error || "Check the values above.");
    return;
  }
  // 409 means an install is already under way, for example from a second tab.
  if (status !== 202 && status !== 409) { show(4); formError(forms[2], data.error); return; }
  ["install-error", "retry", "edit", "ready", "finish"].forEach((id) => { $(id).hidden = true; });
  $("install-title").textContent = "Installing baskr Server";
  $("install-lead").hidden = false;
  $("progress").replaceChildren();
  $("log-box").open = true;
  show(5);
  poll();
}
async function poll() {
  const { status, data } = await api("status");
  if (status === 403) return;
  if (status !== 200) { fail(data.error); return; }
  if (data.state === "closed") { closed(); return; }
  $("progress").replaceChildren(...data.steps.map((step) => {
    const row = el("li", "", { "data-install": step.id });
    row.append(el("strong", step.label), el("span", MARKS[step.status], { class: "badge", "data-level": LEVELS[step.status] }));
    return row;
  }));
  const log = $("log");
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  log.textContent = data.log.join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
  if (data.state === "succeeded") ready(data.result, data.expires_in);
  else if (data.state === "failed") fail(data.error);
  else setTimeout(poll, 300);
}
function fail(message) {
  $("install-title").textContent = "The installation stopped";
  $("install-lead").hidden = true;
  $("install-error").textContent = message;
  ["install-error", "retry", "edit"].forEach((id) => { $(id).hidden = false; });
}
function maskToken(hide) {
  $("r-token").textContent = hide ? "\u2022".repeat(24) : result.operator_token;
  $("toggle-token").textContent = hide ? "Show" : "Hide";
  $("toggle-token").setAttribute("aria-pressed", String(!hide));
}
/* Forget the credentials, also when the installer clears its own copy. */
function closed() {
  result = undefined;
  ["r-url", "r-token", "r-invite", "r-link"].forEach((id) => { $(id).textContent = ""; });
  ["anthropic_api_key", "openai_api_key"].forEach((id) => { $(id).value = ""; });
  launch = "";
  show("closed");
}
function ready(data, expiresIn) {
  result = data;
  setTimeout(closed, expiresIn * 1000);
  const minutes = Math.max(1, Math.round(expiresIn / 60));
  $("install-title").textContent = "baskr Server is ready";
  $("install-lead").hidden = true;
  $("log-box").open = false;
  $("r-name").textContent = data.server_name;
  $("r-url").textContent = data.server_url;
  $("r-link").textContent = data.connect_uri;
  const signIn = Boolean(data.operator_token);
  $("row-token").hidden = $("row-invite").hidden = !signIn;
  if (signIn) { $("r-invite").textContent = data.invite_code; maskToken(true); }
  $("card-note").textContent = signIn
    ? "Save the operator token now. It cannot be shown again. The invite code and connection link work once, and expire in 30 days."
    : "This server has no sign-in and accepts connections from this computer only.";
  $("card-note").textContent += ` This page closes in ${minutes} minute${minutes === 1 ? "" : "s"}.`;
  const steps = [signIn
    ? "Desktop app: open the connection link on the computer you want to connect, then name your workspace."
    : "Desktop app: open the connection link on this computer."];
  steps.push(data.cors_allowed_origins.length
    ? `Web client: open ${data.cors_allowed_origins.join(", ")}, then enter the server URL${signIn ? " and invite code" : ""}.`
    : "Web client: run the installer again and add the client's address in step 2, then connect with the server URL.");
  if (signIn) steps.push("To manage the server and invite more people, sign in with the operator token.");
  $("next").replaceChildren(...steps.map((text) => el("li", text)));
  $("ready").hidden = $("finish").hidden = false;
  $("install-title").focus({ preventScroll: true });
  scrollTo(0, 0);
}
$("toggle-token").onclick = () => maskToken($("toggle-token").getAttribute("aria-pressed") === "true");
document.querySelectorAll("[data-copy]").forEach((button) => {
  button.onclick = async () => {
    const value = { url: result.server_url, token: result.operator_token, invite: result.invite_code, link: result.connect_uri }[button.dataset.copy];
    let copied = true;
    try { await navigator.clipboard.writeText(value); } catch { copied = false; }
    if (!copied && button.dataset.copy === "token") maskToken(false);
    button.textContent = copied ? "Copied" : "Select and copy";
    $("announce").textContent = copied ? "Copied." : "Copying was blocked. Select the text and copy it.";
    setTimeout(() => { button.textContent = "Copy"; }, 2000);
  };
});
$("retry").onclick = install;
$("edit").onclick = () => show(2);
$("finish").onclick = async () => {
  const { status, data } = await api("shutdown", {});
  if (status === 200) closed();
  else if (status !== 403) { $("install-error").textContent = data.error; $("install-error").hidden = false; }
};

sync();
readLaunch();
if (launch) resume(); else lock();
</script>
</body>
</html>
"""
