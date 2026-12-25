"""Runs the real baskr API with throwaway in-memory storage, for the client guide.

    python scripts/guides/client-guide-server.py --port 8000 --name "Example Lab"

capture-client-guide.mjs starts this by itself. It is not a server for real use.

The FastAPI app, its routes, sign-in, invites, and CORS are the real ones from
backend/app. Postgres and Redis are replaced by the in-memory fakes that the
unit tests use, so everything is gone when the process stops. No ingestion job
is scheduled, and provider addresses point at a closed port, so nothing leaves
this computer. All tokens, invite codes, people, and papers are made up.

Needs backend/requirements-dev.txt.
"""

import argparse
import asyncio
import itertools
import os
import sys
import tempfile
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--port", type=int, default=8000)
parser.add_argument("--name", default="Example Lab")
parser.add_argument("--workspace", default="Reef Ecology Group")
parser.add_argument("--cors", default="", help="comma-separated web client origins")
args = parser.parse_args()

OPERATOR_TOKEN = "example-operator-token"
WORKSPACE_TOKEN = "example-workspace-token"
INVITE_CODE = "example-invite-code"
NOWHERE = "http://127.0.0.1:9"

os.environ.update(
    AUTH_DISABLED="false",
    API_AUTH_TOKEN=OPERATOR_TOKEN,
    SERVER_NAME=args.name,
    PUBLIC_SERVER_URL=f"http://127.0.0.1:{args.port}",
    CORS_ALLOWED_ORIGINS=args.cors,
    CORS_ALLOWED_ORIGIN_REGEX="",
    ENV="development",
    RATE_LIMIT_ENABLED="false",
    BACKFILL_ENABLED="false",
    EMBEDDING_PROVIDER="ollama",
    OLLAMA_URL=NOWHERE,
    OPENAI_API_KEY="not-a-key",
    OPENAI_BASE_URL=NOWHERE,
    ANTHROPIC_API_KEY="not-a-key",
    ANTHROPIC_BASE_URL=NOWHERE,
    DATABASE_URL="",
    REDIS_URL=NOWHERE.replace("http", "redis"),
    CONTACT_EMAIL="",
    DIGEST_SMTP_HOST="",
)
backend = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(backend))
# Settings also come from ./.env, so start where there is none.
os.chdir(tempfile.gettempdir())

import fakeredis.aioredis  # noqa: E402
import uvicorn  # noqa: E402

from app import main, workspace  # noqa: E402
from app.auth import hash_token  # noqa: E402
from app.models import (  # noqa: E402
    ContextEvidence, ContextItem, ContextType, FlaggedPaper, Label, Source, Tenant, TenantKind,
)
from app.observations import record  # noqa: E402
from app.pipeline import ingestion_loop  # noqa: E402
from app.storage import redis_client, store  # noqa: E402
from tests.conftest import _DURABLE_FACADE_NAMES, _FakeDurableStore  # noqa: E402

fake = _FakeDurableStore()
for name in _DURABLE_FACADE_NAMES:
    setattr(store, name, getattr(fake, name))
store.ping_durable = fake.ping
store.work_fence = lambda **_: nullcontext()


async def tenant_activity(tenant_id):
    return {"screened_24h": await fake.count_training_log(tenant_id),
            "saved_total": len(await fake.list_archive(tenant_id)),
            "as_of": datetime.now(timezone.utc)}


store.get_tenant_activity = tenant_activity

# Real codes and tokens are 43 random characters. These have the same length,
# but nobody can mistake them for a credential in a screenshot.
_serial = itertools.count(1)
workspace.secrets = SimpleNamespace(
    token_urlsafe=lambda _size: f"example-{next(_serial):04d}-not-a-real-secret".ljust(43, "x"))

QUESTION = "How do reef corals keep their symbionts during marine heatwaves?"
PAPERS = [
    ("Heat-tolerant symbionts delay bleaching in a common reef coral", Label.ANSWERS, Source.BIORXIV, 0.81, 78,
     "Shows that colonies hosting heat-tolerant symbionts bleach later, which addresses your question directly.",
     "heat-tolerant symbionts", ["A. Example", "B. Sample"], 1),
    ("Repeated heatwaves change how corals share carbon with their algae", Label.EXTENDS, Source.OPENALEX, 0.74, 61,
     "Extends your work on heat stress by tracking carbon exchange across three warm seasons.",
     "carbon exchange", ["C. Placeholder", "D. Specimen"], 2),
    ("No lasting benefit of prior heat exposure in transplanted corals", Label.CONTRADICTS, Source.PUBMED, 0.69, 55,
     "Reports no gain in tolerance after transplanting, which conflicts with your note on acclimatization.",
     "acclimatization", ["E. Fictional"], 4),
    ("A low-cost logger for reef temperature at colony scale", Label.EXTENDS, Source.ARXIV, 0.58, 34,
     "Describes a sensor that could replace the hourly loggers in your field protocol.",
     "temperature logging", ["F. Testcase", "G. Dummy"], 6),
]


async def seed():
    now = datetime.now(timezone.utc)
    await store.create_tenant(Tenant(id="default", name=f"{args.name} operators", kind=TenantKind.LAB))
    await store.create_tenant(Tenant(id="reef", name=args.workspace, kind=TenantKind.LAB,
                                     token_ref=hash_token(WORKSPACE_TOKEN)))
    for tenant_id in ("default", "reef"):
        item = ContextItem(id=f"{tenant_id}-question", tenant_id=tenant_id, type=ContextType.QUESTION, text=QUESTION)
        fake.context[item.id] = item
        for index, (title, label, source, score, potential, reason, keyword, authors, age) in enumerate(PAPERS):
            paper = FlaggedPaper(
                id=f"paper-{index}", tenant_id=tenant_id, title=title, abstract="A made-up abstract.",
                authors=authors, source=source, doi=f"10.5555/example.{index}",
                url=f"https://example.com/papers/{index}", published_at=now - timedelta(days=age),
                label=label, reason=reason, keyword=keyword, top_similarity=score,
                breakthrough_potential=potential, flagged_at=now - timedelta(hours=index + 1),
                matched_context=[ContextEvidence(id=item.id, type=item.type, text=item.text, score=score)])
            await store.save_flagged(paper)
            await store.log_classification(paper, tenant_id, label, reason, discarded=False,
                                           top_similarity=score, corpus_hash="example", model="example")
        await store.save_to_archive(tenant_id, "paper-0")
        await record(f"tenant:{tenant_id}", time=now.isoformat(), passed_prefilter=9, classified=9,
                     flagged=len(PAPERS), discarded=5, pending=0, errors=0)
    await store.create_invite(hash_token(INVITE_CODE), "Reading group", now + timedelta(days=30), 5)


async def startup():
    redis_client.set_redis(fakeredis.aioredis.FakeRedis(decode_responses=True))
    await seed()
    # Runs without the ingestion job, so no paper source is ever contacted.
    ingestion_loop.scheduler.scheduler.start()


async def shutdown():
    await redis_client.close_redis()


store.startup, store.shutdown = startup, shutdown

if __name__ == "__main__":
    asyncio.run(uvicorn.Server(uvicorn.Config(
        main.app, host="127.0.0.1", port=args.port, log_level="warning")).serve())
