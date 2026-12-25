"""Database help for the end-to-end tests: one JSON request in, one JSON reply out.

    {"action": "recreate", "admin": <url>, "name": "baskr_e2e_a"}
    {"action": "sql", "url": <url>, "sql": "...", "args": [...]}
    {"action": "flag", "tenant": "...", "title": "..."}      uses DATABASE_URL

`recreate` refuses any name without the baskr_e2e_ prefix, so it can never drop
a database that the tests did not create.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys

import asyncpg


async def recreate(admin: str, name: str) -> None:
    if not re.fullmatch(r"baskr_e2e_[a-z]+", name):
        raise ValueError("refusing to replace a database that is not a test database")
    connection = await asyncpg.connect(admin, ssl=False)
    try:
        await connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await connection.execute(f'CREATE DATABASE "{name}"')
    finally:
        await connection.close()


async def sql(url: str, statement: str, args: list) -> list[dict]:
    connection = await asyncpg.connect(url, ssl=False)
    try:
        return [dict(row) for row in await connection.fetch(statement, *args)]
    finally:
        await connection.close()


async def flag(tenant: str, title: str) -> str:
    """Store a flagged paper the way the screener does, without calling a model."""
    from app.models import FlaggedPaper, Label, Source
    from app.storage import store
    paper = FlaggedPaper(title=title, abstract=f"Abstract of {title}", source=Source.OPENALEX, tenant_id=tenant,
                         label=Label.ANSWERS, reason=f"Reason for {title}", top_similarity=0.9)
    try:
        await store.save_flagged(paper)
    finally:
        await store.shutdown()
    return paper.id


async def main() -> None:
    request = json.load(sys.stdin)
    action = request.pop("action")
    if action == "recreate":
        result = await recreate(request["admin"], request["name"])
    elif action == "sql":
        result = await sql(request["url"], request["sql"], request["args"])
    elif action == "flag":
        result = await flag(request["tenant"], request["title"])
    else:
        raise ValueError(f"unknown action {action}")
    print(json.dumps(result, default=str))


asyncio.run(main())
