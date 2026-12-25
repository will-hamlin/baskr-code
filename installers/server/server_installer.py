#!/usr/bin/env python3
"""baskr Server installer.

Checks the computer, writes ``.env.server`` (and ``Caddyfile.server`` for
automatic HTTPS), starts ``compose.server.yml``, and creates the first
operator token and invite code.

    python installers/server/server_installer.py                 # setup wizard
    python installers/server/server_installer.py --cli           # terminal prompts
    python installers/server/server_installer.py --non-interactive --dry-run

Standard library only: this runs before anything is installed. The wizard
(wizard.py) calls the same validation, rendering, and install functions.
"""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import os
import re
import secrets as _secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = "compose.server.yml"
ENV_FILE = ".env.server"
CADDY_TEMPLATE = "Caddyfile.server.example"
CADDY_FILE = "Caddyfile.server"
CADDY_PLACEHOLDER = "<your-domain.example.org>"
COMPOSE_PROJECT = "baskr-server"
PGDATA_VOLUME = f"{COMPOSE_PROJECT}_baskr_pgdata"
# Caddy's fixed address on baskr-proxy, a network it shares with the server only.
CADDY_PROXY_IP = "172.31.240.10"
OLLAMA_MODEL = "nomic-embed-text"
OPERATOR_TENANT_ID = "server-operator"
INVITE_DAYS = 30

DEPLOY_MODES = ("local", "lan", "public_https")
EMBEDDING_PROVIDERS = ("ollama", "openai")
AUTH_MODES = ("token_and_invite", "local_open")
LOCAL_ORIGIN_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# Before this release, a port published on 127.0.0.1 could be reached by other
# devices on the same network segment. That is harmless with tokens only.
MIN_OPEN_ENGINE_MAJOR = 28
OPEN_ENGINE_REMEDY = ("Running without tokens needs Docker Engine 28.0.0 or newer, because older versions can expose "
                      "a 127.0.0.1 port to other devices. Choose token_and_invite, or upgrade Docker Engine to 28.0.0 "
                      "or newer.")


class ConfigError(ValueError):
    """Invalid configuration. ``errors`` maps a field name to its message."""

    def __init__(self, errors: dict[str, str]):
        self.errors = dict(errors)
        super().__init__("; ".join(f"{name}: {message}" for name, message in self.errors.items()))


class InstallError(RuntimeError):
    """An install step failed. The message says what to do next."""


# --- configuration ---------------------------------------------------------


@dataclass
class ServerConfig:
    server_name: str = "baskr Server"
    deploy_mode: Literal["local", "lan", "public_https"] = "local"
    bind_host: str = "127.0.0.1"
    port: int = 8000
    public_server_url: str = ""
    cors_allowed_origins: list[str] = field(default_factory=list)
    embedding_provider: Literal["ollama", "openai"] = "ollama"
    anthropic_api_key: str = field(default="", repr=False)
    openai_api_key: str = field(default="", repr=False)
    contact_email: str = ""
    auth_mode: Literal["token_and_invite", "local_open"] = "token_and_invite"
    operator_name: str = ""
    operator_contact: str = ""
    enable_caddy_tls: bool = False


SECRET_FIELDS = ("anthropic_api_key", "openai_api_key")

# C0 and C1 controls plus the Unicode line separators: none may reach .env.
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_HOST_LABEL = re.compile(r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?", re.I)
_EMAIL = re.compile(r"[^@\s,;<>\"'()]+@[^@\s,;<>\"'()]+\.[^@\s,;<>\"'()]+")
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_hostname(host: str) -> bool:
    labels = host.split(".")
    # A numeric last label means a mistyped IPv4 address, not a name.
    return 0 < len(host) <= 253 and all(map(_HOST_LABEL.fullmatch, labels)) and not labels[-1].isdigit()


def _is_loopback(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    return _is_ip(host) and ipaddress.ip_address(host).is_loopback


def _parse_http_url(value: str) -> tuple[Any, str]:
    """Return (split URL, "") or (None, reason)."""
    if re.search(r"\s", value) or "\\" in value:
        return None, "must not contain spaces or backslashes"
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return None, "is not a valid URL"
    if url.scheme not in ("http", "https"):
        return None, "must start with http:// or https://"
    host = url.hostname or ""
    if not (_is_hostname(host) or _is_ip(host)) or "%" in host or port == 0 or url.netloc.endswith(":"):
        return None, "needs a valid hostname, such as https://baskr.example.org"
    if url.username is not None or url.password is not None or "@" in url.netloc:
        return None, "must not contain a username or password"
    if "?" in value or "#" in value:
        return None, "must not contain a query string or fragment"
    return url, ""


def _short_ip(host: str) -> str:
    """The usual spelling of an address. Anything else is returned as it is."""
    return str(ipaddress.ip_address(host)) if _is_ip(host) else host


def _bracketed(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _netloc(url: Any) -> str:
    """Lowercase host, plus the port unless it is the scheme's default."""
    host = _bracketed(_short_ip(url.hostname))
    default = 443 if url.scheme == "https" else 80
    return host if url.port in (None, default) else f"{host}:{url.port}"


def validate_config(cfg: ServerConfig) -> ServerConfig:
    """Return a normalized copy, or raise ConfigError naming every bad field."""
    errors: dict[str, str] = {}
    out = replace(cfg)

    def fail(name: str, message: str) -> None:
        errors.setdefault(name, message)

    # Everything below ends up in an env file, so check raw characters before
    # any parsing. urlsplit, for one, silently drops newlines.
    for item in fields(ServerConfig):
        value = getattr(cfg, item.name)
        if item.name == "cors_allowed_origins":
            if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
                fail(item.name, "Enter a list of origins.")
                continue
            texts = list(value)
        elif item.name == "port":
            if isinstance(value, bool) or not isinstance(value, int):
                fail(item.name, "Enter a whole number between 1024 and 65535.")
            continue
        elif item.name == "enable_caddy_tls":
            if not isinstance(value, bool):
                fail(item.name, "Choose on or off.")
            continue
        elif not isinstance(value, str):
            fail(item.name, "Enter text.")
            continue
        else:
            texts = [value]
        for text in texts:
            if _CONTROL.search(text):
                fail(item.name, "Remove line breaks and control characters.")
            elif "\\" in text:
                fail(item.name, "Remove the backslash.")
            elif len(text) > 1000:
                fail(item.name, "Use 1,000 characters or fewer.")
    if errors:
        raise ConfigError(errors)

    for name in ("server_name", "bind_host", "public_server_url", "contact_email",
                 "operator_name", "operator_contact"):
        setattr(out, name, getattr(cfg, name).strip())

    if not out.server_name:
        fail("server_name", "Enter a server name.")
    elif len(out.server_name) > 120:
        fail("server_name", "Use 120 characters or fewer.")
    if out.deploy_mode not in DEPLOY_MODES:
        fail("deploy_mode", "Choose local, lan, or public_https.")
    if out.embedding_provider not in EMBEDDING_PROVIDERS:
        fail("embedding_provider", "Choose ollama or openai.")
    if out.auth_mode not in AUTH_MODES:
        fail("auth_mode", "Choose token_and_invite or local_open.")
    if not 1024 <= out.port <= 65535:
        fail("port", "Enter a port between 1024 and 65535.")

    # Network
    if not _is_ip(out.bind_host) or "%" in out.bind_host:
        fail("bind_host", "Enter an IP address, such as 127.0.0.1 or 0.0.0.0.")
    elif out.deploy_mode == "local" and not ipaddress.ip_address(out.bind_host).is_loopback:
        fail("bind_host", "Local mode listens on 127.0.0.1 only. Choose LAN or public HTTPS to accept other devices.")
    elif (out.deploy_mode == "public_https" and not out.enable_caddy_tls
          and not _is_loopback(out.bind_host)):
        # The port itself speaks plain HTTP, whatever the proxy in front does.
        fail("bind_host", "With your own HTTPS proxy, the server listens on 127.0.0.1 only, so that nobody can reach it "
                          "without encryption. For a proxy on another computer, choose LAN and keep the https:// URL.")
    if "bind_host" not in errors:
        out.bind_host = _short_ip(out.bind_host)

    host = ""
    if not out.public_server_url:
        fail("public_server_url", "Enter the URL clients will use to reach this server.")
    else:
        url, reason = _parse_http_url(out.public_server_url)
        if url is None:
            fail("public_server_url", f"The server URL {reason}.")
        else:
            host = _short_ip(url.hostname)
            # Clients accept an origin only and add /api paths themselves.
            out.public_server_url = f"{url.scheme}://{_netloc(url)}"
            if url.path not in ("", "/"):
                fail("public_server_url", "The server URL must end after the hostname or port. Remove the path.")
            elif host in ("0.0.0.0", "::"):
                fail("public_server_url", "0.0.0.0 is a listen address. Enter an address clients can open.")
            elif out.deploy_mode == "public_https" and url.scheme != "https":
                fail("public_server_url", "Public servers need an https:// URL.")
            elif out.deploy_mode == "local" and "bind_host" not in errors and not (
                    url.scheme == "http" and (url.port or 80) == out.port
                    and (host == out.bind_host or host == "localhost" and out.bind_host in LOCAL_ORIGIN_HOSTS)):
                # Clients get this address in the connection link, so the server has to listen on it.
                fail("public_server_url", f"This server opens at http://{_bracketed(out.bind_host)}:{out.port}. "
                                          "Enter that address, or choose LAN or public HTTPS.")
            elif out.deploy_mode != "local" and _is_loopback(host):
                fail("public_server_url", "Other devices cannot reach a loopback address. Enter this server's address.")
            elif out.enable_caddy_tls and out.deploy_mode == "public_https":
                if _is_ip(host) or "." not in host or "_" in host or host.endswith(_PRIVATE_SUFFIXES):
                    fail("public_server_url", "Automatic HTTPS needs a public domain name, not an IP address or local name.")
                elif url.port not in (None, 443):
                    fail("public_server_url", "Automatic HTTPS serves the domain itself. Remove the port.")

    origins: list[str] = []
    for origin in out.cors_allowed_origins:
        origin = origin.strip()
        if not origin:
            continue
        if "*" in origin:
            fail("cors_allowed_origins", "Wildcards are not allowed. List each origin.")
            continue
        url, reason = _parse_http_url(origin)
        if url is None:
            fail("cors_allowed_origins", f"The origin {origin!r} {reason}." if "@" not in origin
                 else "An origin must not contain a username or password.")
        elif url.path:
            fail("cors_allowed_origins", f"The origin {origin!r} must end after the hostname or port, with no slash or path.")
        else:
            normalized = f"{url.scheme}://{_netloc(url)}"
            if normalized not in origins:
                origins.append(normalized)
    out.cors_allowed_origins = origins

    # Providers
    for name, label, needed in (
        ("anthropic_api_key", "Anthropic", True),
        ("openai_api_key", "OpenAI", out.embedding_provider == "openai"),
    ):
        key = getattr(out, name)
        if needed and not key:
            fail(name, f"Enter an {label} API key.")
        elif key and not re.fullmatch(r"[\x21-\x7e]+", key):
            fail(name, "An API key contains no spaces or special characters. Paste it again.")
    if out.contact_email and not _EMAIL.fullmatch(out.contact_email):
        fail("contact_email", "Enter an email address, or leave this empty.")

    # Access. An open server must stay on this computer in every respect.
    if out.auth_mode == "local_open":
        if out.enable_caddy_tls:
            fail("auth_mode", "A server published over HTTPS needs tokens and invite codes.")
        elif out.bind_host != "127.0.0.1" or out.deploy_mode != "local":
            fail("auth_mode", "Running without tokens is only allowed in Local mode on 127.0.0.1.")
        elif host and host not in LOCAL_ORIGIN_HOSTS:
            fail("auth_mode", "Running without tokens needs a server URL on localhost, 127.0.0.1, or [::1].")
        # A website listed here could use the open server from a visitor's
        # browser. The wizard shows these fields on different steps, so name both.
        if any(urlsplit(origin).hostname not in LOCAL_ORIGIN_HOSTS for origin in origins):
            fail("cors_allowed_origins", "Without tokens, only web clients on localhost, 127.0.0.1, or [::1] are "
                                         "allowed. Remove the other origins, or choose token_and_invite.")
            fail("auth_mode", "Running without tokens allows web clients on this computer only. "
                              "Remove the other web client origins, or choose token_and_invite.")
    if out.enable_caddy_tls and out.deploy_mode != "public_https":
        fail("enable_caddy_tls", "Automatic HTTPS is available for public HTTPS servers only.")

    if errors:
        raise ConfigError(errors)
    return out


def config_from_mapping(data: Mapping[str, Any]) -> ServerConfig:
    """Build a config from form, flag, or environment input, filling defaults.

    An empty listen address follows the deployment mode, and an empty URL in
    Local mode becomes the loopback address. The result is not yet validated.
    """
    values: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for item in fields(ServerConfig):
        value = data.get(item.name)
        if value is None:
            continue
        if item.name == "port":
            if isinstance(value, str) and re.fullmatch(r"[0-9]{1,5}", value.strip()):
                value = int(value)
            if isinstance(value, bool) or not isinstance(value, int):
                errors[item.name] = "Enter a whole number between 1024 and 65535."
        elif item.name == "enable_caddy_tls":
            if not isinstance(value, bool):
                errors[item.name] = "Choose on or off."
        elif item.name == "cors_allowed_origins":
            if isinstance(value, str):
                # Trim spaces only: a stray line break must still be refused.
                value = [part.strip(" ") for part in value.split(",") if part.strip(" ")]
            elif not isinstance(value, list):
                errors[item.name] = "Enter a comma-separated list of origins."
        elif not isinstance(value, str):
            errors[item.name] = "Enter text."
        values[item.name] = value
    if errors:
        raise ConfigError(errors)
    mode = values.get("deploy_mode", "local")
    if not values.get("bind_host", "").strip(" "):
        values["bind_host"] = "0.0.0.0" if mode == "lan" else "127.0.0.1"
    if mode == "local" and not values.get("public_server_url", "").strip(" "):
        values["public_server_url"] = f"http://{_bracketed(values['bind_host'].strip(' '))}:{values.get('port', 8000)}"
    return ServerConfig(**values)


def public_config(cfg: ServerConfig) -> dict[str, Any]:
    """The configuration without its secrets, safe to show or print."""
    return {k: v for k, v in asdict(cfg).items() if k not in SECRET_FIELDS}


def security_summary(cfg: ServerConfig) -> list[dict[str, str]]:
    """What protects this server, and what the operator still has to handle."""
    def ok(text: str) -> dict[str, str]:
        return {"level": "ok", "text": text}

    def warn(text: str) -> dict[str, str]:
        return {"level": "warning", "text": text}

    lines = []
    if cfg.auth_mode == "local_open":
        lines.append(warn("No sign-in. Any program or person using this computer can open the server."))
    else:
        lines.append(ok("Every request needs a token. The server stores only a hash of each token and invite code."))
    if cfg.enable_caddy_tls:
        lines.append(ok(f"Caddy serves HTTPS on ports 80 and 443. Port {cfg.port} stays on 127.0.0.1."))
    elif _is_loopback(cfg.bind_host):
        lines.append(ok(f"Port {cfg.port} listens on {cfg.bind_host}, so other devices cannot connect to it directly."))
        if cfg.deploy_mode == "public_https":
            lines.append(warn(f"Your own HTTPS proxy must forward to {_bracketed(cfg.bind_host)}:{cfg.port}. This installer does not set it up."))
    else:
        where = "every network interface" if cfg.bind_host in ("0.0.0.0", "::") else cfg.bind_host
        lines.append(warn(f"Port {cfg.port} listens on {where}. Docker can bypass host firewall rules."))
        if cfg.public_server_url.startswith("http://"):
            lines.append(warn("Traffic uses plain HTTP. Use this on a trusted network or over Tailscale only."))
    lines.append(ok("Postgres, Redis, and Ollama have no published ports." if cfg.embedding_provider == "ollama"
                    else "Postgres and Redis have no published ports."))
    lines.append(ok("The database password is random and generated on this computer."))
    count = len(cfg.cors_allowed_origins)
    lines.append(ok("No browser origins are allowed." if not count else
                    f"Only {count} listed browser origin{'s are' if count > 1 else ' is'} allowed. Wildcards are refused."))
    lines.append(ok("Rate limits apply to sign-in attempts, searches, and paid AI requests."))
    lines.append(ok(f"API keys are saved in {ENV_FILE} on this computer, readable by your account only."
                    if os.name == "posix" else
                    f"API keys are saved in {ENV_FILE} on this computer, with the permissions of its folder."))
    return lines


# --- rendering -------------------------------------------------------------


def generate_secrets() -> dict[str, str]:
    return {name: _secrets.token_urlsafe(32)
            for name in ("postgres_password", "operator_token", "initial_invite_code")}


def quote_env(value: str) -> str:
    """Quote a value so Compose and dotenv parsers read it back unchanged.

    Single quotes switch off ``$`` interpolation and comments. The parsers
    disagree about backslashes, so those are refused along with line breaks.
    """
    if _CONTROL.search(value) or "\\" in value:
        raise ValueError("env values must not contain control characters or backslashes")
    if re.fullmatch(r"[A-Za-z0-9_./:@%+,=-]*", value):
        return value
    return "'" + value.replace("'", "\\'") + "'"


def render_server_env(cfg: ServerConfig, secrets: Mapping[str, str]) -> str:
    cfg = validate_config(cfg)
    ollama = cfg.embedding_provider == "ollama"
    password = secrets["postgres_password"]
    if not password:
        raise ValueError("postgres_password must not be empty")
    # Behind Caddy only Caddy is public, whatever address was entered.
    bind = "127.0.0.1" if cfg.enable_caddy_tls else cfg.bind_host
    sections: list[tuple[str, dict[str, str]]] = [
        ("Server", {
            "SERVER_NAME": cfg.server_name,
            "SERVER_BIND_HOST": _bracketed(bind),
            "SERVER_PORT": str(cfg.port),
            "PUBLIC_SERVER_URL": cfg.public_server_url,
            # An https:// URL means that a proxy publishes this server, also in LAN mode.
            "ENV": "production" if cfg.public_server_url.startswith("https://") else "development",
            "AUTH_DISABLED": "true" if cfg.auth_mode == "local_open" else "false",
            "CORS_ALLOWED_ORIGINS": ",".join(cfg.cors_allowed_origins),
            "RATE_LIMIT_ENABLED": "true",
        }),
        ("Data stores, reachable on the private Docker network only", {
            "POSTGRES_PASSWORD": password,
            "DATABASE_URL": f"postgresql://postgres:{quote(password, safe='')}@postgres:5432/baskr",
            "DATABASE_SSL": "disable",
            "REDIS_URL": "redis://redis:6379",
        }),
        ("AI providers", {
            "EMBEDDING_PROVIDER": cfg.embedding_provider,
            "EMBEDDING_MODEL": OLLAMA_MODEL if ollama else "text-embedding-3-small",
            "EMBEDDING_DIMS": "768" if ollama else "1536",
            **({"OLLAMA_URL": "http://ollama:11434"} if ollama else {"OPENAI_API_KEY": cfg.openai_api_key}),
            "ANTHROPIC_API_KEY": cfg.anthropic_api_key,
        }),
        ("Contact details", {
            "CONTACT_EMAIL": cfg.contact_email,
            "OPERATOR_NAME": cfg.operator_name,
            "OPERATOR_CONTACT": cfg.operator_contact,
        }),
    ]
    if cfg.enable_caddy_tls:
        # Without this, rate limits would treat all visitors as one address.
        # Caddy replaces any X-Forwarded-For a visitor sends. Requests that
        # reach the server any other way come from a different address.
        sections.append(("Trust the client address that Caddy forwards", {"FORWARDED_ALLOW_IPS": CADDY_PROXY_IP}))
    lines = ["# Written by the baskr Server installer. Contains secrets: do not share or commit."]
    for title, values in sections:
        lines += ["", f"# {title}"]
        lines += [f"{key}={quote_env(value)}" for key, value in values.items()]
    return "\n".join(lines) + "\n"


# Keys the installer owns. Anything else found in an existing file was added by
# the operator (mail settings, limits, policy links) and is carried over.
_MANAGED_KEYS = frozenset("""
    SERVER_NAME SERVER_BIND_HOST SERVER_PORT PUBLIC_SERVER_URL ENV AUTH_DISABLED CORS_ALLOWED_ORIGINS
    RATE_LIMIT_ENABLED POSTGRES_PASSWORD DATABASE_URL DATABASE_SSL REDIS_URL EMBEDDING_PROVIDER
    EMBEDDING_MODEL EMBEDDING_DIMS OLLAMA_URL OPENAI_API_KEY ANTHROPIC_API_KEY CONTACT_EMAIL OPERATOR_NAME
    OPERATOR_CONTACT FORWARDED_ALLOW_IPS BASKR_SERVER_ENV BASKR_CADDYFILE
""".split())
# Compose reads these from the env file too. They could start Caddy or rename the
# project behind the installer's back, so they are never carried over.
_COMPOSE_KEYS = frozenset({"COMPOSE_FILE", "COMPOSE_PROFILES", "COMPOSE_PROJECT_NAME", "COMPOSE_ENV_FILES"})
_ENV_LINE = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*")


def _unquote_env_value(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1].replace("\\" + raw[0], raw[0])
    return raw


def read_env_values_ci(text: str, key: str) -> list[tuple[str, str]]:
    """Return every (name, unquoted value) matching ``key`` case-insensitively."""
    target = key.upper()
    results: list[tuple[str, str]] = []
    for line in text.splitlines():
        match = _ENV_LINE.fullmatch(line)
        if match and match[1].upper() == target:
            results.append((match[1], _unquote_env_value(match[2])))
    return results


def read_unique_env_value_ci(text: str, key: str) -> str:
    """Read ``key`` case-insensitively, refusing conflicting non-empty values."""
    matches = read_env_values_ci(text, key)
    non_empty = [value for _, value in matches if value]
    if len(set(non_empty)) > 1:
        names = ", ".join(dict.fromkeys(name for name, value in matches if value))
        raise InstallError(
            f"Existing .env.server defines conflicting values for {key} ({names}). "
            f"Keep a single {key} entry before running the installer again."
        )
    return non_empty[-1] if non_empty else ""


def read_env_value(text: str, key: str) -> str:
    """Read one value written by quote_env. Returns "" when it is missing."""
    found = ""
    for line in text.splitlines():
        match = _ENV_LINE.fullmatch(line)
        if match and match[1] == key:
            found = match[2]
    return _unquote_env_value(found)


def _operator_lines(existing: str) -> list[str]:
    matches = ((line, _ENV_LINE.fullmatch(line)) for line in existing.splitlines())
    return [line for line, match in matches if match and match[1].upper() not in _MANAGED_KEYS | _COMPOSE_KEYS]


def render_caddyfile(public_server_url: str, repo_root: Path | str = REPO_ROOT) -> str:
    """Fill the domain into Caddyfile.server.example."""
    cfg = validate_config(ServerConfig(
        deploy_mode="public_https", public_server_url=public_server_url,
        enable_caddy_tls=True, anthropic_api_key="unused"))
    template = (Path(repo_root) / CADDY_TEMPLATE).read_text(encoding="utf-8")
    if CADDY_PLACEHOLDER not in template:
        raise InstallError(f"{CADDY_TEMPLATE} has no {CADDY_PLACEHOLDER} placeholder. Restore the original file.")
    return template.replace(CADDY_PLACEHOLDER, urlsplit(cfg.public_server_url).hostname)


def _write_atomic(path: Path, content: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates the file as 0600, so secrets are never briefly readable.
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "posix":
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_server_env(path: Path | str, content: str) -> None:
    """Replace the env file in one step, readable by its owner only on POSIX."""
    _write_atomic(Path(path), content, 0o600)


def build_connect_uri(server_url: str, invite_code: str | None = None) -> str:
    """Connection link, identical to the one the backend builds for invites."""
    server = server_url.strip().rstrip("/")
    if not server:
        return ""
    uri = f"baskr://connect?server={quote(server, safe='')}"
    return f"{uri}&invite={quote(invite_code, safe='')}" if invite_code else uri


# --- Docker commands -------------------------------------------------------

# Runs inside the server container. The writes match db.create_tenant and
# db.create_invite, on one connection: if either fails, neither is kept, and an
# earlier operator token still works. Both secrets arrive on stdin, so they
# never appear in a process list or a log.
_BOOTSTRAP = f"""\
import asyncio, json, sys
from datetime import datetime, timedelta, timezone
from app.auth import hash_token
from app.storage import db, store

async def bootstrap(data):
    try:
        pool = await db.get_pool()
        async with pool.acquire() as conn:
            async with conn.transaction():
                active = await conn.fetchval("SELECT active FROM tenants WHERE id = $1 FOR UPDATE", {OPERATOR_TENANT_ID!r})
                if active is False:
                    sys.exit("The operator workspace was deactivated and cannot be reused.")
                await conn.execute(
                    "INSERT INTO tenants (id, kind, name, token_ref, is_operator) VALUES ($1, 'lab', $2, $3, true) "
                    "ON CONFLICT (id) DO UPDATE SET is_operator = true, kind = EXCLUDED.kind, "
                    "name = EXCLUDED.name, token_ref = EXCLUDED.token_ref",
                    {OPERATOR_TENANT_ID!r}, data["name"], hash_token(data["operator_token"]))
                await conn.execute(
                    "INSERT INTO workspace_invites (code_hash, note, expires_at, max_uses) VALUES ($1, $2, $3, 1)",
                    hash_token(data["initial_invite_code"]), "Server installer",
                    datetime.now(timezone.utc) + timedelta(days={INVITE_DAYS}))
    finally:
        await store.shutdown()

asyncio.run(bootstrap(json.load(sys.stdin)))
print("Operator token and invite code saved.")
"""

# /api/health answers 200 even when a dependency is down, so read the body.
# compose.server.yml runs this same script as the container health check.
HEALTH_CHECK = """\
import json, sys, urllib.request
with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=3) as reply:
    data = json.load(reply)
if not (data.get("status") == "ok" and data.get("postgres") == "up"
        and data.get("redis") == "up" and data.get("scheduler") == "running"):
    sys.exit("The server is not ready: " + json.dumps(data))
"""


# Caddy's own API, inside its container, answers once the configuration is
# loaded. If Caddy refused the configuration, the container is not running.
# The certificate is not checked: Caddy may still be waiting for DNS.
CADDY_CHECK = ("for i in $(seq 30); do wget -q -O /dev/null http://127.0.0.1:2019/config/ && exit 0; sleep 1; done; "
               "echo 'Caddy is not ready.'; exit 1")


def build_compose_commands(cfg: ServerConfig, repo_root: Path | str = REPO_ROOT,
                           env_file: Path | str = ENV_FILE) -> list[dict[str, Any]]:
    """The Docker Compose steps, in order.

    Each step has ``id``, ``label``, ``argv``, and ``cwd``. ``stdin`` lists the
    secrets the step reads from standard input as a JSON object. No argv ever
    contains a secret.
    """
    ollama = cfg.embedding_provider == "ollama"
    base = ["docker", "compose", "-f", COMPOSE_FILE, "--env-file", str(env_file)]
    if ollama:
        base += ["--profile", "ollama"]
    if cfg.enable_caddy_tls:
        base += ["--profile", "tls"]
    steps: list[dict[str, Any]] = []

    def add(step_id: str, label: str, *argv: str, stdin: tuple[str, ...] = ()) -> None:
        steps.append({"id": step_id, "label": label, "argv": [*base, *argv],
                      "stdin": list(stdin), "cwd": str(repo_root)})

    if ollama:
        add("ollama-start", "Start Ollama", "up", "-d", "--wait", "ollama")
        add("ollama-pull", f"Download the {OLLAMA_MODEL} model", "exec", "-T", "ollama", "ollama", "pull", OLLAMA_MODEL)
    if not cfg.enable_caddy_tls:
        # Compose leaves a container running when its profile is no longer
        # selected, so an earlier Caddy would keep publishing this server.
        # Without -v, its certificates stay in caddy_data and caddy_config.
        steps.append({"id": "caddy-remove", "label": "Remove any earlier HTTPS proxy", "stdin": [],
                      "argv": ["docker", "compose", "-f", COMPOSE_FILE, "--env-file", str(env_file),
                               "--profile", "tls", "rm", "-s", "-f", "caddy"], "cwd": str(repo_root)})
    add("services-start", "Build and start the server", "up", "-d", "--build", "--wait")
    if cfg.enable_caddy_tls:
        # Compose does not notice a changed Caddyfile. Always restart, because an
        # earlier attempt may have saved the file and stopped before this step.
        add("caddy-restart", "Apply the HTTPS configuration", "restart", "caddy")
        add("caddy-health", "Check that the HTTPS proxy is ready", "exec", "-T", "caddy", "sh", "-c", CADDY_CHECK)
    add("server-health", "Check that the server is ready", "exec", "-T", "server", "python", "-c", HEALTH_CHECK)
    if cfg.auth_mode != "local_open":
        add("credentials", "Create the operator token and invite code", "exec", "-T", "server", "python", "-c",
            _BOOTSTRAP, stdin=("operator_token", "initial_invite_code"))
    return steps


def display_command(argv: list[str]) -> str:
    """One readable line per command: inline Python is shown as a placeholder."""
    shown = ["<health check script>" if arg in (HEALTH_CHECK, CADDY_CHECK) else
             "<bootstrap script, secrets on stdin>" if "\n" in arg else arg for arg in argv]
    return " ".join(f'"{arg}"' if " " in arg and not arg.startswith("<") else arg for arg in shown)


def _docker_env() -> dict[str, str]:
    """Environment for Docker without anything that could override .env.server.

    Compose prefers shell variables over --env-file. A stray SERVER_BIND_HOST
    could otherwise publish a server that was validated as local only.
    """
    drop = _MANAGED_KEYS | _COMPOSE_KEYS
    env = {key: value for key, value in os.environ.items() if key.upper() not in drop}
    env["COMPOSE_ANSI"] = "never"
    return env


# --- preflight -------------------------------------------------------------


def _probe(*argv: str) -> tuple[bool, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=30, stdin=subprocess.DEVNULL, env=_docker_env())
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    return done.returncode == 0, done.stdout.strip()


def engine_supports_loopback_isolation(docker_version: str) -> bool:
    """Whether this Docker Engine keeps 127.0.0.1 ports on this computer. Unknown means no."""
    match = re.match(r"v?(\d+)\.\d+", docker_version)
    return match is not None and int(match[1]) >= MIN_OPEN_ENGINE_MAJOR


def require_no_caddy() -> None:
    """Raise unless Docker confirms that no Caddy container of this project is running.

    Asks Docker, not Compose: some Compose versions report an error for a
    service that has no container yet.
    """
    ok, running = _probe("docker", "ps", "--quiet", "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}",
                         "--filter", "label=com.docker.compose.service=caddy")
    if not ok:
        raise InstallError("Docker did not confirm that the earlier HTTPS proxy is stopped. Check that Docker is "
                           "running, then try again.")
    if running:
        raise InstallError("The earlier HTTPS proxy is still running, and it could publish this server. "
                           f"Run: docker rm -f {' '.join(running.split())}. Then try again.")


def port_available(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name == "nt":
            # Without this, Windows lets a second socket share a busy port.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except PermissionError:
            # Ports below 1024 on POSIX: Docker can publish them, we cannot test.
            return port < 1024
        except OSError:
            return False
    return True


def _check(check_id: str, label: str, ok: bool, detail: str, remedy: str = "", severity: str = "error") -> dict[str, Any]:
    return {"id": check_id, "label": label, "ok": ok, "severity": "ok" if ok else severity,
            "detail": detail, "remedy": "" if ok else remedy}


def check_preflight(port: int = 8000, repo_root: Path | str = REPO_ROOT,
                    env_path: Path | str | None = None) -> list[dict[str, Any]]:
    """Check this computer. A failed check with severity "error" blocks installing."""
    root = Path(repo_root)
    env_path = Path(env_path) if env_path else root / ENV_FILE
    existing = env_path.is_file()

    cli = shutil.which("docker") is not None
    checks = [_check(
        "docker_cli", "Docker", cli, "The docker command is installed." if cli else "The docker command was not found.",
        "Install Docker Desktop, or Docker Engine on Linux, then open a new terminal and run the installer again.")]

    ok, version = _probe("docker", "compose", "version", "--short") if cli else (False, "")
    match = re.match(r"v?(\d+)\.", version)
    ok = ok and match is not None and int(match[1]) >= 2
    checks.append(_check(
        "docker_compose", "Docker Compose v2", ok,
        f"Compose {version.lstrip('v')} is installed." if ok else "Docker Compose v2 was not found.",
        "Update Docker Desktop, or install the docker-compose-plugin package on Linux."))

    ok, os_type = _probe("docker", "info", "--format", "{{.OSType}}") if cli else (False, "")
    windows = ok and os_type == "windows"
    checks.append(_check(
        "docker_daemon", "Docker is running", ok and not windows,
        "Docker is set to Windows containers." if windows else
        "Docker is running." if ok else "Docker did not respond.",
        "Switch Docker Desktop to Linux containers." if windows else
        "Start Docker Desktop and wait until it is running. On Linux, run: sudo systemctl start docker"))

    ok, version = _probe("docker", "version", "--format", "{{.Server.Version}}") if cli else (False, "")
    version = version if ok else ""
    isolated = engine_supports_loopback_isolation(version)
    checks.append({**_check(
        "docker_engine", "Docker Engine version", isolated,
        f"Docker Engine {version} is running." if version else "The Docker Engine version is unknown.",
        OPEN_ENGINE_REMEDY, severity="warning"),
        "docker_version": version, "engine_supports_loopback_isolation": isolated})

    free = port_available(port)
    checks.append(_check(
        "port", f"Port {port}", free, f"Port {port} is free." if free else f"Port {port} is in use.",
        "This is expected if baskr Server is already running here. Otherwise choose another port." if existing else
        "Choose another port, or stop the program that uses it.",
        severity="warning" if existing else "error"))

    missing = [name for name in (COMPOSE_FILE, "backend/Dockerfile", CADDY_TEMPLATE) if not (root / name).is_file()]
    checks.append(_check(
        "files", "Installer files", not missing,
        "All installer files are present." if not missing else f"Missing: {', '.join(missing)}.",
        "Download the complete baskr project and run the installer from it."))

    checks.append(_check(
        "existing_env", "Earlier installation", not existing,
        f"{ENV_FILE} already exists." if existing else "No earlier installation was found.",
        "Installing again keeps the database, its password, and settings you added. "
        "It replaces the settings from this installer, and the operator token.",
        severity="warning"))
    return checks


def blocking(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [check for check in checks if not check["ok"] and check["severity"] == "error"]


# --- install ---------------------------------------------------------------

DEMO_SECRETS = {
    "postgres_password": "demo-database-password",
    "operator_token": "demo-operator-token",
    "initial_invite_code": "demo-invite-code",
}
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# progress(kind, value): ("step", (id, "running"|"done"|"failed", label)) or ("log", line)
Progress = Callable[[str, Any], None]
Runner = Callable[[dict[str, Any], str | None, Callable[[str], None]], int]


def run_step(step: dict[str, Any], stdin: str | None, log: Callable[[str], None]) -> int:
    """Run one command, passing each distinct output line to ``log``."""
    try:
        process = subprocess.Popen(
            step["argv"], cwd=step["cwd"], env=_docker_env(), text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except OSError as exc:
        log(f"Could not start docker: {exc}")
        return 127
    if stdin is not None:
        try:
            process.stdin.write(stdin)
            process.stdin.close()
        except OSError:
            pass  # The command exited early. Its exit code says why.
    previous = ""
    for raw in process.stdout:
        line = _ANSI.sub("", raw).strip()
        if line and line != previous:
            log(line)
            previous = line
    return process.wait()


def install_steps(cfg: ServerConfig) -> list[dict[str, str]]:
    """The steps shown to the operator, in the order run_install reports them."""
    return [{"id": "check", "label": "Check this computer"},
            {"id": "configure", "label": "Save the server configuration"},
            *({"id": step["id"], "label": step["label"]} for step in build_compose_commands(cfg))]


def write_configuration(cfg: ServerConfig, secrets: Mapping[str, str], root: Path,
                        target: Path) -> list[str]:
    """Write .env.server, and Caddyfile.server for automatic HTTPS, into ``target``.

    Returns the written paths.
    """
    env_path, caddy_path = target / ENV_FILE, target / CADDY_FILE
    existing = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
    if cfg.auth_mode == "local_open" and any(val for _, val in read_env_values_ci(existing, "CORS_ALLOWED_ORIGIN_REGEX")):
        raise InstallError(
            "Existing .env.server sets CORS_ALLOWED_ORIGIN_REGEX, which cannot be used in local_open mode. "
            "Remove CORS_ALLOWED_ORIGIN_REGEX from .env.server, or choose token_and_invite."
        )
    kept = read_unique_env_value_ci(existing, "POSTGRES_PASSWORD")
    if kept and kept != secrets["postgres_password"]:
        # Dry runs and demos must not lock an operator out of a real database.
        raise InstallError(f"{env_path} belongs to an existing installation. Choose another folder.")
    content = render_server_env(cfg, secrets)
    extra = _operator_lines(existing)
    if target != root:
        # Lets Compose find both files from --env-file alone.
        extra += [f"BASKR_SERVER_ENV={quote_env(env_path.as_posix())}",
                  f"BASKR_CADDYFILE={quote_env(caddy_path.as_posix())}"]
    if extra:
        content += "\n# Added by the operator, or for a custom location\n" + "\n".join(extra) + "\n"
    written = []
    if cfg.enable_caddy_tls:
        caddyfile = render_caddyfile(cfg.public_server_url, root)
        _write_atomic(caddy_path, caddyfile, 0o644)
        written.append(str(caddy_path))
    write_server_env(env_path, content)
    return [*written, str(env_path)]


def run_install(cfg: ServerConfig, *, repo_root: Path | str = REPO_ROOT, output_dir: Path | str | None = None,
                demo: bool = False, progress: Progress | None = None, runner: Runner = run_step) -> dict[str, Any]:
    """Validate, write the configuration, start the stack, and create credentials.

    Demo mode runs no commands and writes files only when output_dir is given.
    """
    cfg = validate_config(cfg)
    report = progress or (lambda kind, value: None)
    root = Path(repo_root).resolve()
    target = Path(output_dir).resolve() if output_dir else root
    env_path = target / ENV_FILE
    secrets = dict(DEMO_SECRETS) if demo else generate_secrets()
    hidden = [value for value in (*secrets.values(), cfg.anthropic_api_key, cfg.openai_api_key) if value]

    def log(line: str) -> None:
        for value in hidden:
            line = line.replace(value, "[hidden]")
        report("log", line)

    labels = {step["id"]: step["label"] for step in install_steps(cfg)}
    current = "check"

    def mark(status: str) -> None:
        report("step", (current, status, labels[current]))

    try:
        mark("running")
        if demo:
            time.sleep(0.08)
        else:
            checks = check_preflight(cfg.port, root, env_path)
            problems = blocking(checks)
            if cfg.auth_mode == "local_open":
                problems += [c for c in checks if c["id"] == "docker_engine" and not c["ok"]]
            if problems:
                raise InstallError(" ".join(f"{p['detail']} {p['remedy']}" for p in problems))
            existing = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
            if cfg.enable_caddy_tls and not existing:
                busy = [str(p) for p in (80, 443) if not port_available(p, "0.0.0.0")]
                if busy:
                    raise InstallError(f"Automatic HTTPS needs ports 80 and 443. In use: {', '.join(busy)}. "
                                       "Stop the program that uses them, then try again.")
            # Postgres reads its password only when the volume is first created.
            kept = read_unique_env_value_ci(existing, "POSTGRES_PASSWORD")
            if kept:
                secrets["postgres_password"] = kept
                hidden.append(kept)
            elif _probe("docker", "volume", "inspect", PGDATA_VOLUME)[0]:
                raise InstallError(
                    f"A baskr Server database exists, but {env_path} with its password does not. Restore that file. "
                    f"To erase the old data instead, run: docker volume rm {PGDATA_VOLUME}")
        mark("done")

        current = "configure"
        mark("running")
        written: list[str] = []
        if not demo or output_dir:
            written = write_configuration(cfg, secrets, root, target)
            for path in written:
                log(f"Saved {path}")
        else:
            time.sleep(0.08)
            log("Demo preview: no files were written.")
        mark("done")

        env_arg = ENV_FILE if target == root else str(env_path)
        for step in build_compose_commands(cfg, root, env_arg):
            current, labels[step["id"]] = step["id"], step["label"]
            mark("running")
            if demo:
                time.sleep(0.1)
                log(f"Demo preview: {step['label'].lower()}.")
            else:
                payload = None
                if step["stdin"]:
                    payload = json.dumps({"name": cfg.server_name, **{k: secrets[k] for k in step["stdin"]}})
                code = runner(step, payload, log)
                if code:
                    raise InstallError(
                        f"{step['label']} failed (exit code {code}). See the log, fix the cause, and try again. "
                        f"For service logs, run: docker compose -f {COMPOSE_FILE} --env-file {env_arg} logs")
                if step["id"] == "caddy-remove":
                    require_no_caddy()
            mark("done")
    except (InstallError, OSError) as exc:
        mark("failed")
        if isinstance(exc, OSError):
            raise InstallError(f"Could not read or write a file: {exc}") from exc
        raise

    is_open = cfg.auth_mode == "local_open"
    invite = None if is_open else secrets["initial_invite_code"]
    return {
        "server_name": cfg.server_name,
        "server_url": cfg.public_server_url,
        "auth_mode": cfg.auth_mode,
        "operator_token": None if is_open else secrets["operator_token"],
        "invite_code": invite,
        "connect_uri": build_connect_uri(cfg.public_server_url, invite),
        "cors_allowed_origins": cfg.cors_allowed_origins,
        "files": written,
        "demo": demo,
    }


def describe_plan(cfg: ServerConfig, output_dir: Path | str | None = None) -> str:
    """What an install would do, without any secret."""
    cfg = validate_config(cfg)
    env_arg = str(Path(output_dir).resolve() / ENV_FILE) if output_dir else ENV_FILE
    lines = ["Configuration"]
    lines += [f"  {key}: {', '.join(value) if isinstance(value, list) else value}"
              for key, value in public_config(cfg).items()]
    lines += ["", "Security"]
    lines += [f"  {'!' if item['level'] == 'warning' else '-'} {item['text']}" for item in security_summary(cfg)]
    lines += ["", "Commands"]
    lines += [f"  {display_command(step['argv'])}" for step in build_compose_commands(cfg, env_file=env_arg)]
    return "\n".join(lines)


# --- command line ----------------------------------------------------------

# Flag destination -> environment fallback. API keys have no flag on purpose:
# arguments are visible to other users in the process list.
_ENV_FALLBACK = {
    "server_name": "SERVER_NAME",
    "port": "SERVER_PORT",
    "public_server_url": "PUBLIC_SERVER_URL",
    "cors_allowed_origins": "CORS_ALLOWED_ORIGINS",
    "embedding_provider": "EMBEDDING_PROVIDER",
    "contact_email": "CONTACT_EMAIL",
    "operator_name": "OPERATOR_NAME",
    "operator_contact": "OPERATOR_CONTACT",
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "openai_api_key": "OPENAI_API_KEY",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="server_installer.py", description="Install or update baskr Server with Docker Compose.",
        epilog="API keys are read from ANTHROPIC_API_KEY and OPENAI_API_KEY, or prompted for. They are never flags.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--wizard", action="store_true", help="open the setup wizard in a browser (default)")
    mode.add_argument("--cli", action="store_true", help="answer prompts in this terminal")
    mode.add_argument("--non-interactive", action="store_true", help="use flags and environment variables only")
    parser.add_argument("--dry-run", action="store_true",
                        help="validate and print the plan; write files only with --output-dir, and never run Docker")
    parser.add_argument("--demo-mode", action="store_true", help="simulate the install without Docker")
    parser.add_argument("--output-dir", metavar="PATH", help=f"write {ENV_FILE} and {CADDY_FILE} here, not in the project")
    parser.add_argument("--port", type=int, default=0, help="port for the setup wizard itself (default: any free port)")
    parser.add_argument("--no-browser", action="store_true", help="print the wizard address without opening it")

    server = parser.add_argument_group("server settings")
    server.add_argument("--server-name")
    server.add_argument("--deploy-mode", choices=DEPLOY_MODES)
    server.add_argument("--bind-host", help="IP address to listen on (default: 127.0.0.1, or 0.0.0.0 for lan)")
    server.add_argument("--server-port", dest="server_port", help="port for baskr Server (default: 8000)")
    server.add_argument("--public-server-url", help="URL clients use to reach this server")
    server.add_argument("--cors-allowed-origins", metavar="ORIGINS", help="comma-separated web client origins")
    server.add_argument("--embedding-provider", choices=EMBEDDING_PROVIDERS)
    server.add_argument("--contact-email", help="address sent to paper sources, as they ask of automated clients")
    server.add_argument("--auth-mode", choices=AUTH_MODES)
    server.add_argument("--operator-name")
    server.add_argument("--operator-contact")
    server.add_argument("--enable-caddy-tls", action="store_true", default=None,
                        help="obtain HTTPS certificates automatically with Caddy")
    return parser


def _gather(args: argparse.Namespace) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for item in fields(ServerConfig):
        value = getattr(args, "server_port" if item.name == "port" else item.name, None)
        if value is None:
            value = os.environ.get(_ENV_FALLBACK.get(item.name, ""), None) or None
        if value is not None:
            data[item.name] = value
    if args.demo_mode:
        data.setdefault("anthropic_api_key", "demo-anthropic-key")
        if data.get("embedding_provider") == "openai":
            data.setdefault("openai_api_key", "demo-openai-key")
    return data


def _field_error(data: Mapping[str, Any], name: str) -> str:
    try:
        validate_config(config_from_mapping(data))
    except ConfigError as exc:
        return exc.errors.get(name, "")
    return ""


def prompt_config(data: dict[str, Any], ask: Callable[[str], str] = input,
                  ask_secret: Callable[[str], str] = getpass.getpass) -> dict[str, Any]:
    """Fill ``data`` from terminal prompts, repeating a question until it is valid."""
    def question(name: str, label: str, default: str = "", secret: bool = False) -> None:
        default = str(data.get(name) or default)
        hint = " [saved in environment]" if secret and default else f" [{default}]" if default else ""
        while True:
            answer = (ask_secret if secret else ask)(f"{label}{hint}: ").strip()
            data[name] = answer or default
            error = _field_error(data, name)
            if not error:
                return
            print(f"  {error}")

    def choose(name: str, label: str, options: tuple[tuple[str, str], ...]) -> None:
        values = [value for value, _ in options]
        default = data.get(name) if data.get(name) in values else values[0]
        print(f"\n{label}")
        for number, (_, text) in enumerate(options, 1):
            print(f"  {number}. {text}")
        while True:
            answer = ask(f"Choose 1 to {len(options)} [{values.index(default) + 1}]: ").strip()
            if not answer or (answer.isdecimal() and 1 <= int(answer) <= len(options)):
                data[name] = values[int(answer) - 1] if answer else default
                error = _field_error(data, name)
                if not error:
                    return
                print(f"  {error}")

    question("server_name", "Server name", "baskr Server")
    choose("deploy_mode", "Who can reach this server?", (
        ("local", "Local: this computer only"),
        ("lan", "LAN or Tailscale: devices on a private network"),
        ("public_https", "Public HTTPS: anyone with an invite, at your domain")))
    question("port", "Server port", "8000")
    if data["deploy_mode"] == "local":
        data["bind_host"] = "127.0.0.1"
        question("public_server_url", "Server URL", f"http://127.0.0.1:{data['port']}")
    elif data["deploy_mode"] == "lan":
        question("bind_host", "Listen address", "0.0.0.0")
        question("public_server_url", "Server URL, such as http://192.168.1.20:8000")
    else:
        choose("enable_caddy_tls", "How is HTTPS provided?", (
            (True, "Automatically with Caddy (needs ports 80 and 443)"),
            (False, "By my own reverse proxy")))
        question("public_server_url", "Server URL, such as https://baskr.example.org")
    question("cors_allowed_origins", "Web client origins, comma-separated, e.g. http://127.0.0.1:4173 (optional)")
    choose("embedding_provider", "Which embedding provider?", (
        ("ollama", f"Local Ollama ({OLLAMA_MODEL}, free)"),
        ("openai", "OpenAI (text-embedding-3-small)")))
    question("anthropic_api_key", "Anthropic API key (hidden)", secret=True)
    if data["embedding_provider"] == "openai":
        question("openai_api_key", "OpenAI API key (hidden)", secret=True)
    question("contact_email", "Contact email for paper sources (optional)")
    if data["deploy_mode"] == "local":
        choose("auth_mode", "How do people sign in?", (
            ("token_and_invite", "Token and invite codes (recommended)"),
            ("local_open", "No sign-in, on 127.0.0.1 only")))
    else:
        data["auth_mode"] = "token_and_invite"
    question("operator_name", "Operator name shown to users (optional)")
    question("operator_contact", "Operator contact shown to users (optional)")
    return data


def _print_result(result: dict[str, Any]) -> None:
    print("\nDemo preview finished. Nothing was installed." if result["demo"] else "\nbaskr Server is ready.")
    print(f"  Server name      {result['server_name']}\n  Server URL       {result['server_url']}")
    if result["operator_token"]:
        print(f"  Operator token   {result['operator_token']}\n  Invite code      {result['invite_code']}")
    print(f"  Connection link  {result['connect_uri']}")
    if result["operator_token"]:
        print(f"\nSave the operator token now. It is not stored anywhere and cannot be shown again."
              f"\nThe invite code works once and expires in {INVITE_DAYS} days.")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # Docker prints characters that legacy Windows code pages cannot encode.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.wizard and args.dry_run:
        parser.error("--dry-run works with --cli or --non-interactive")
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")

    try:
        if not (args.cli or args.non_interactive or args.dry_run):
            # Windows reports the NUL device as a terminal, so check both ends.
            terminal = sys.stdin.isatty() and sys.stdout.isatty()
            if not (args.wizard or args.demo_mode or terminal):
                parser.error("no terminal found; choose --non-interactive, or --wizard to serve the setup page")
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import wizard
            return wizard.serve(port=args.port, open_browser=not args.no_browser, demo=args.demo_mode,
                                output_dir=args.output_dir)

        data = _gather(args)
        if args.cli:
            data = prompt_config(data)
        cfg = validate_config(config_from_mapping(data))
        if args.dry_run or args.cli:
            print(("\n" if args.cli else "") + describe_plan(cfg, args.output_dir))
        if args.dry_run:
            if args.output_dir:
                secrets = DEMO_SECRETS if args.demo_mode else generate_secrets()
                written = write_configuration(cfg, secrets, REPO_ROOT, Path(args.output_dir).resolve())
                print("\nSaved\n  " + "\n  ".join(written))
            print("\nDry run finished. Docker was not started.")
            return 0
        if args.cli and input("\nInstall now? [Y/n]: ").strip().lower() not in ("", "y", "yes"):
            print("Nothing was changed.")
            return 0

        def progress(kind: str, value: Any) -> None:
            if kind == "log":
                print(f"    {value}", flush=True)
            elif value[1] == "running":
                print(f"{value[2]}...", flush=True)

        _print_result(run_install(cfg, output_dir=args.output_dir, demo=args.demo_mode, progress=progress))
        return 0
    except ConfigError as exc:
        print("The configuration is not valid:", file=sys.stderr)
        for name, message in exc.errors.items():
            print(f"  {name}: {message}", file=sys.stderr)
        return 2
    except InstallError as exc:
        print(f"\nInstall stopped. {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
