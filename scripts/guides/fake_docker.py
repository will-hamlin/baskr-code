#!/usr/bin/env python3
"""A stand-in for the docker command, used only to take guide screenshots.

It starts nothing. It answers the commands that installers/server/ runs with
sample output, so the real installer and wizard can finish on a computer
without Docker. See capture-server-guide.mjs.

    python fake_docker.py --install DIR     # put a docker command into DIR

Environment:

    FAKE_DOCKER_GATE   Path of a file. The server build waits until it exists.
    FAKE_DOCKER_FAIL   "ollama-pull" makes the model download fail.
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

DIGEST = "970aa74c0a90"


def install(target: Path) -> None:
    """Create DIR/docker, or DIR/docker.exe on Windows.

    The installer starts "docker" without a shell, and Windows then finds .exe
    files only. pip carries the launcher that it uses for its own commands.
    """
    target.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve()
    if os.name != "nt":
        body = source.read_text(encoding="utf-8").split("\n", 1)[1]
        script = target / "docker"
        script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        script.chmod(0o755)
        return
    from pip._vendor.distlib.scripts import ScriptMaker
    staging = target / "source"
    staging.mkdir(exist_ok=True)
    shutil.copyfile(source, staging / "docker")
    maker = ScriptMaker(str(staging), str(target))
    maker.executable = sys.executable
    maker.make("docker")


def say(*lines: str) -> None:
    for line in lines:
        print(line, flush=True)
        time.sleep(0.02)


def containers(*names: str) -> None:
    for name in names:
        say(f" Container baskr-server-{name}-1  Started")
    for name in names:
        say(f" Container baskr-server-{name}-1  Healthy")


def wait_for_gate() -> None:
    gate = os.environ.get("FAKE_DOCKER_GATE")
    deadline = time.monotonic() + 60
    while gate and not os.path.exists(gate):
        if time.monotonic() > deadline:
            sys.exit("fake docker: the capture script did not continue")
        time.sleep(0.05)


def compose(args: list) -> int:
    if args[:1] == ["version"]:
        say("2.39.2")
        return 0
    # Skip the global options: -f FILE, --env-file FILE, and --profile NAME.
    while args and args[0].startswith("-"):
        args = args[2:]
    if args[:1] == ["up"] and args[-1] == "ollama":
        layers = [f"{number:02d}e5a{number:02d}c7b{number:02d}" for number in range(1, 5)]
        say(" ollama Pulling", *(f" {layer} Pulling fs layer" for layer in layers),
            *(f" {layer} Pull complete" for layer in layers), " ollama Pulled")
        say(" Network baskr-server_baskr-net  Created", ' Volume "baskr-server_baskr_models"  Created')
        containers("ollama")
    elif args[:1] == ["up"]:
        say(" Image postgres:16-alpine  Pulled", " Image redis/redis-stack-server:latest  Pulled",
            " Image baskr-server-server  Building")
        wait_for_gate()
        say(" Image baskr-server-server  Built")
        containers("postgres", "redis", "server")
    elif args[:1] == ["rm"]:
        say("No stopped containers")
    elif "pull" in args:
        say("pulling manifest")
        if os.environ.get("FAKE_DOCKER_FAIL") == "ollama-pull":
            say('Error: pull model manifest: Get "https://registry.ollama.ai/v2/library/nomic-embed-text/manifests/latest": '
                "dial tcp: lookup registry.ollama.ai: no such host")
            return 1
        say(f"pulling {DIGEST}: 100%", "verifying sha256 digest", "writing manifest", "success")
    elif args[:1] == ["exec"] and "json.load(sys.stdin)" in args[-1]:
        json.load(sys.stdin)
        say("Operator token and invite code saved.")
    elif args[:1] == ["exec"] and "/api/health" in args[-1]:
        pass  # The real check prints nothing when the server is ready.
    else:
        sys.exit(f"fake docker: unexpected compose command {args[:3]}")
    return 0


def main(args: list) -> int:
    if args[:1] == ["compose"]:
        return compose(args[1:])
    if args[:1] == ["info"]:
        say("linux")
    elif args[:1] == ["version"]:
        say("28.3.3")
    elif args[:1] == ["ps"]:
        pass  # No earlier HTTPS proxy is running.
    elif args[:2] == ["volume", "inspect"]:
        return 1  # No earlier database exists.
    else:
        sys.exit(f"fake docker: unexpected command {args[:3]}")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--install"]:
        install(Path(sys.argv[2]))
    else:
        sys.exit(main(sys.argv[1:]))
