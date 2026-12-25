"""Starts throwaway stores for the end-to-end tests when CI has not provided them.

    python local_stores.py <folder with initdb and pg_ctl>

Creates a new PostgreSQL cluster in a temporary folder and two Redis Stack
substitutes, prints their addresses as one line of JSON, and removes everything
when standard input closes. That happens even if the test runner crashes.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def main() -> None:
    import redis_substitute

    suffix = ".exe" if os.name == "nt" else ""
    tools = Path(sys.argv[1])
    root = Path(tempfile.mkdtemp(prefix="baskr-e2e-stores-"))
    data, port = root / "data", free_port()

    def run(tool: str, *args: str) -> None:
        # pg_ctl leaves the server running with the handles it was given, so
        # inherited pipes would never close.
        with (root / f"{tool}.log").open("ab") as log:
            subprocess.run([str(tools / (tool + suffix)), *args], check=True, stdin=subprocess.DEVNULL,
                           stdout=log, stderr=log, timeout=120)

    started = False
    try:
        run("initdb", "-D", str(data), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C", "--no-sync")
        options = f"-p {port} -c listen_addresses=127.0.0.1 -c fsync=off"
        if os.name != "nt":
            options += f" -c unix_socket_directories={root}"
        run("pg_ctl", "-D", str(data), "-l", str(root / "postgres.log"), "-o", options, "-w", "start")
        started = True
        redis = [redis_substitute.start() for _ in range(2)]
        print(json.dumps({"database": f"postgresql://postgres@127.0.0.1:{port}/postgres",
                          "redis": [url for _, url in redis]}), flush=True)
        sys.stdin.read()
    except subprocess.CalledProcessError:
        for log in root.glob("*.log"):
            print(log.read_text(encoding="utf-8", errors="replace"), file=sys.stderr)
        raise
    finally:
        if started:
            run("pg_ctl", "-D", str(data), "-m", "immediate", "-w", "stop")
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
