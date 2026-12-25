#!/usr/bin/env python3
"""Build the public release as a fresh repository with one commit.

The private repository's history contains personal email addresses, removed
datasets and internal notes. The public repository therefore starts from a
snapshot of a reviewed ref, never from the private history.

    python scripts/make_public_snapshot.py --ref dev --out ../baskr-public

The script exports the ref, removes the paths listed in .publicignore, scans
what is left, and creates a new repository with a single commit. It never
pushes anywhere. Any finding stops it unless --allow-findings is given.
"""
from __future__ import annotations

import argparse
import io
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Paths that must never be published, whatever .publicignore says.
FORBIDDEN_PATHS = [
    re.compile(r"^experiments/"),
    re.compile(r"(^|/)\.env(\..+)?$"),
    re.compile(r"\.(jsonl|sqlite|db|pem|key|p12)$"),
    re.compile(r"^backend/scripts/demo_backfill_dataset\.json$"),
    re.compile(r"^backend/eval/(context\.json|papers\.jsonl)$"),
]
ALLOWED_PATHS = [re.compile(r"(^|/)\.env\.example$")]

# Content that should not appear in a public tree: (name, pattern).
CONTENT_CHECKS = [
    ("Anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI key", re.compile(r"sk-(proj-)?[A-Za-z0-9]{32,}")),
    ("JWT", re.compile(r"eyJhbGciOi[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("personal email", re.compile(r"[A-Za-z0-9._%+-]+@(gmail\.com|colorado\.edu|hackcu\.org)")),
    ("private wiki reference", re.compile(r"baskr-observer-repo")),
    ("local user path", re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+\w+|/Users/[a-z]\w*/|/home/[a-z]\w*/")),
]
TEXT_SUFFIXES = {
    ".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".json", ".md", ".yml", ".yaml", ".toml", ".ini", ".cfg",
    ".sql", ".sh", ".ps1", ".cmd", ".html", ".css", ".txt", ".conf", ".example", "",
}
SKIP_CONTENT = {"package-lock.json", "LICENSE", "make_public_snapshot.py"}


def run(*args: str, cwd: Path | None = None, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, check=True, **kwargs)


def load_ignore(tree: Path) -> list[str]:
    path = tree / ".publicignore"
    if not path.exists():
        return []
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def scan(tree: Path) -> list[str]:
    findings: list[str] = []
    for path in sorted(p for p in tree.rglob("*") if p.is_file()):
        rel = path.relative_to(tree).as_posix()
        if rel.startswith(".git/"):
            continue
        if any(p.search(rel) for p in FORBIDDEN_PATHS) and not any(p.search(rel) for p in ALLOWED_PATHS):
            findings.append(f"forbidden path: {rel}")
            continue
        if path.name in SKIP_CONTENT or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            for name, pattern in CONTENT_CHECKS:
                if pattern.search(line):
                    findings.append(f"{name}: {rel}:{number}")
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ref", default="dev", help="ref to publish (default: dev)")
    parser.add_argument("--out", required=True, help="directory to create; must not exist")
    parser.add_argument("--message", default="Initial public release", help="commit message")
    parser.add_argument("--author", default="baskr contributors <noreply@baskr.invalid>",
                        help="author and committer of the single commit, as 'Name <email>'")
    parser.add_argument("--allow-findings", action="store_true",
                        help="create the commit even if the scan reports findings")
    args = parser.parse_args()

    out = Path(args.out).resolve()
    if out.exists():
        print(f"{out} already exists; choose a new directory.", file=sys.stderr)
        return 2
    match = re.fullmatch(r"\s*(.+?)\s*<([^<>]+)>\s*", args.author)
    if not match:
        print("--author must look like 'Name <email>'.", file=sys.stderr)
        return 2
    name, email = match.groups()

    sha = run("git", "rev-parse", args.ref, cwd=ROOT, capture_output=True, text=True).stdout.strip()
    archive = run("git", "archive", "--format=tar", sha, cwd=ROOT, capture_output=True).stdout
    out.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(out, filter="data")

    removed = []
    for rel in load_ignore(out):
        target = out / rel
        if target.is_file():
            target.unlink()
            removed.append(rel)
        elif target.is_dir():
            shutil.rmtree(target)
            removed.append(rel + "/")
    (out / ".publicignore").unlink(missing_ok=True)

    findings = scan(out)
    print(f"Exported {args.ref} ({sha[:7]}) to {out}")
    print(f"Removed {len(removed)} listed path(s): " + (", ".join(removed) or "none"))
    if findings:
        print(f"\n{len(findings)} finding(s):")
        for finding in findings:
            print("  " + finding)
        if not args.allow_findings:
            print("\nNo commit created. Fix the findings on the source branch, add the path to "
                  ".publicignore, or rerun with --allow-findings after reviewing each one.", file=sys.stderr)
            return 1
    else:
        print("Scan: no findings.")

    identity = ["-c", f"user.name={name}", "-c", f"user.email={email}", "-c", "commit.gpgsign=false"]
    run("git", "init", "-q", "-b", "main", cwd=out)
    run("git", "add", "-A", cwd=out)
    run("git", *identity, "commit", "-q", "-m", args.message, cwd=out)
    files = run("git", "ls-files", cwd=out, capture_output=True, text=True).stdout.count("\n")
    print(f"\nCreated a repository with one commit and {files} files. Nothing was pushed.")
    print("Review it, then add your public remote and push when you are ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
