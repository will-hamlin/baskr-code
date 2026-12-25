#!/usr/bin/env python3
"""
============================================================================
 DEMO SEED LOADER  —  NOT FOR PRODUCTION
============================================================================

Throwaway helper that populates Baskr's research *context* with an example
researcher's publication corpus so a demo / overnight run has something to
screen incoming papers against.

It pulls a researcher's works from the OpenAlex API (no API key required),
reconstructs each abstract, and either:

  * writes them to a JSONL file (default), and/or
  * POSTs them to a running Baskr backend at /api/context/text (--post).

Every seeded context item is prefixed with a "[DEMO]" marker so demo data is
obvious in the Context view and trivial to clean up afterwards (filter on the
marker, or just FLUSHDB the dev Redis).

Pass the OpenAlex author id of the researcher whose corpus you want to use
with --author (required). Look one up at https://openalex.org/authors.

Examples
--------
  # Dump 100 abstracts to a JSONL file (no backend needed):
  python scripts/demo_seed_context.py --author A0000000000 --limit 100 --out demo_context.jsonl

  # Seed a running backend directly:
  python scripts/demo_seed_context.py --author A0000000000 --limit 50 --post --api-base http://localhost:8000

Run from the backend/ directory so the optional `app` import resolves.
============================================================================
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

# Loud, unmissable marker stamped onto every seeded item.
DEMO_MARKER = "[DEMO]"

OPENALEX_WORKS = "https://api.openalex.org/works"
DEFAULT_API_BASE = "http://localhost:8000"
_PAGE_SIZE = 200  # OpenAlex max per page


# --- abstract reconstruction -------------------------------------------------
# Reuse Baskr's own reconstructor when importable; otherwise fall back to a
# local copy so this script also runs standalone (no app on sys.path).
try:  # pragma: no cover - convenience import
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.pipeline.sources import _reconstruct_abstract  # type: ignore
except Exception:  # noqa: BLE001
    def _reconstruct_abstract(inverted: dict | None) -> str | None:
        if not inverted:
            return None
        positions: list[tuple[int, str]] = []
        for word, idxs in inverted.items():
            for i in idxs:
                positions.append((i, word))
        positions.sort()
        return " ".join(word for _, word in positions) or None


def fetch_works(author: str, limit: int, mailto: str) -> list[dict]:
    """Page through OpenAlex works for an author, returning {title, abstract, doi}."""
    out: list[dict] = []
    cursor = "*"
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        while cursor and len(out) < limit:
            params = {
                "filter": f"authorships.author.id:{author}",
                "per-page": str(min(_PAGE_SIZE, limit - len(out))),
                "select": "title,abstract_inverted_index,doi,publication_date",
                "cursor": cursor,
                "mailto": mailto,  # OpenAlex "polite pool"
            }
            resp = client.get(OPENALEX_WORKS, params=params)
            resp.raise_for_status()
            payload = resp.json()
            for work in payload.get("results", []):
                abstract = _reconstruct_abstract(work.get("abstract_inverted_index"))
                title = (work.get("title") or "").strip()
                if not (title and abstract):
                    continue  # need both to make a useful context item
                out.append(
                    {
                        "title": title,
                        "abstract": abstract,
                        "doi": work.get("doi"),
                        "published": work.get("publication_date"),
                    }
                )
                if len(out) >= limit:
                    break
            cursor = payload.get("meta", {}).get("next_cursor")
    return out


def to_context_text(work: dict, marker: bool) -> str:
    """Render a work as a single context blob (optionally demo-marked)."""
    body = f"{work['title']}\n\n{work['abstract']}"
    return f"{DEMO_MARKER} {body}" if marker else body


def write_jsonl(works: list[dict], path: Path, marker: bool) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for w in works:
            fh.write(json.dumps({"text": to_context_text(w, marker), "type": "note"}) + "\n")
    print(f"  wrote {len(works)} items -> {path}")


def post_to_backend(works: list[dict], api_base: str, ctx_type: str, marker: bool) -> None:
    url = api_base.rstrip("/") + "/api/context/text"
    print(f"  POSTing {len(works)} items -> {url}")
    print("  (each POST rebuilds the context index; this is intentionally serial)")
    ok = 0
    with httpx.Client(timeout=60) as client:
        for i, w in enumerate(works, 1):
            try:
                r = client.post(url, json={"text": to_context_text(w, marker), "type": ctx_type})
                r.raise_for_status()
                ok += 1
            except Exception as exc:  # noqa: BLE001 - demo script, keep going
                print(f"    ! item {i} failed: {exc}")
            if i % 10 == 0:
                print(f"    {i}/{len(works)} ...")
            time.sleep(0.05)  # be gentle on the index rebuild
    print(f"  seeded {ok}/{len(works)} context items")


def main() -> int:
    p = argparse.ArgumentParser(description="DEMO loader: seed Baskr context from OpenAlex.")
    p.add_argument("--author", required=True,
                   help="OpenAlex author id, e.g. A0000000000")
    p.add_argument("--limit", type=int, default=100, help="max works to load (default 100)")
    p.add_argument("--out", default="demo_context.jsonl",
                   help="JSONL output path (default demo_context.jsonl); use '' to skip")
    p.add_argument("--post", action="store_true", help="also POST items to a running backend")
    p.add_argument("--api-base", default=DEFAULT_API_BASE,
                   help=f"backend base url for --post (default {DEFAULT_API_BASE})")
    p.add_argument("--type", default="note",
                   choices=["question", "finding", "assumption", "method", "note"],
                   help="ContextType for posted items (default note)")
    p.add_argument("--mailto", default="demo@baskr.local",
                   help="email for the OpenAlex polite pool")
    p.add_argument("--no-marker", action="store_true",
                   help=f"do NOT prefix items with the {DEMO_MARKER} marker")
    args = p.parse_args()

    marker = not args.no_marker

    print("=" * 64)
    print(" DEMO SEED LOADER - seeding throwaway example context")
    print(f"   author={args.author}  limit={args.limit}  marker={marker}")
    print("=" * 64)

    works = fetch_works(args.author, args.limit, args.mailto)
    if not works:
        print("  no works with abstracts found — check the author id", file=sys.stderr)
        return 1
    print(f"  fetched {len(works)} works with abstracts")

    if args.out:
        write_jsonl(works, Path(args.out), marker)
    if args.post:
        post_to_backend(works, args.api_base, args.type, marker)

    print("done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
