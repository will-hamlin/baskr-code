-- baskr durable schema (Postgres / Supabase).
--
-- System of record for everything the user would be upset to lose: their saved
-- archive, research context, settings, the flagged review feed, and the dedup
-- guard. Redis holds only rebuildable/derived state (vector indexes, embedding
-- cache, metrics) and is safe to wipe — the context vector index is rebuilt
-- from this store at boot.
--
-- Columns mirror the pydantic models in app/models.py. Idempotent, and safe to
-- run against BOTH a fresh database and a pre-tenancy one: each table block is a
-- CREATE TABLE IF NOT EXISTS (fresh install gets the tenant-aware shape) followed
-- by ALTER ... ADD COLUMN IF NOT EXISTS / guarded DO blocks (upgrade an existing
-- table in place). Ordering matters: a column must be added before any index or
-- constraint that references it, so the per-table ALTERs live INSIDE each block,
-- not in a trailing migrations section.
--
-- MULTI-TENANCY (central processing model, Step 1): a tenant is a lab OR a
-- subscription topic (see the tenants.kind column). User data (context, flagged
-- feed, archive, per-tenant settings) carries a tenant_id. The dedup guard
-- (seen_dois) stays GLOBAL — a paper is fetched and seen once for everyone; only
-- its screening result is per tenant.

-- ---------------------------------------------------------------------------
-- Tenants — one row per lab or subscription topic. Screening machinery is the
-- same for both; kind only affects how the tenant is presented/onboarded. A
-- `default` tenant is always seeded so existing single-tenant rows (whose
-- tenant_id defaults to 'default') have a parent, and so the app boots with a
-- usable tenant before any real onboarding (Step 2 auth) exists.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tenants (
    id         text        PRIMARY KEY,
    kind       text        NOT NULL DEFAULT 'lab' CHECK (kind IN ('lab', 'topic')),
    name       text        NOT NULL,
    -- Opaque reference to the tenant's bearer token, populated in Step 2
    -- (auth → tenant resolution). Null until then.
    token_ref  text,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- The default tenant is the migration anchor: every pre-tenancy row defaults its
-- tenant_id to 'default', so that tenant must exist. Idempotent.
INSERT INTO tenants (id, kind, name)
VALUES ('default', 'lab', 'Default')
ON CONFLICT (id) DO NOTHING;

-- A bearer token resolves to at most one tenant (Step 2 auth). token_ref holds a
-- hash of the token, never the token itself. Partial index so many tenants may
-- have no token (NULL) without colliding.
CREATE UNIQUE INDEX IF NOT EXISTS tenants_token_ref_idx
    ON tenants (token_ref) WHERE token_ref IS NOT NULL;

-- ---------------------------------------------------------------------------
-- Settings — GLOBAL pipeline knobs, a single row (id is a fixed sentinel).
-- Stored as JSONB so the Settings model can evolve (new knobs like
-- title_gate_threshold) without a migration. Per-tenant screening preferences
-- (vector_threshold, discard_labels, label_filter) live in tenant_settings.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS settings (
    id   boolean PRIMARY KEY DEFAULT true CHECK (id),
    data jsonb   NOT NULL
);

-- ---------------------------------------------------------------------------
-- Per-tenant settings — one row per tenant, holding that tenant's screening
-- preferences (thresholds, discard labels, feed filters). Separate from the
-- global `settings` row so each tenant tunes its own screening without touching
-- shared pipeline knobs (sources, poll interval, per-tick caps).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tenant_settings (
    tenant_id text  PRIMARY KEY,
    data      jsonb NOT NULL
);

-- ---------------------------------------------------------------------------
-- Context items — the user's research background, per tenant. Source of truth
-- from which the Redis context vector index is rebuilt at boot. seq preserves
-- insertion order (Redis used a list). A context item belongs to exactly one
-- tenant, so its id stays globally unique (PK is id alone); tenant_id scopes
-- reads and the vector-index rebuild.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS context_items (
    id            text        PRIMARY KEY,
    tenant_id     text        NOT NULL DEFAULT 'default',
    type          text        NOT NULL,
    text          text        NOT NULL,
    embedding_key text,
    -- True for baskr-synthesized items (the auto-generated open-question surface),
    -- so a refresh replaces only machine-made items, never user-authored ones.
    auto_generated boolean NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now(),
    seq           bigserial
);
-- Upgrade a pre-tenancy table before the tenant_id index below references it.
ALTER TABLE context_items ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'default';
ALTER TABLE context_items ADD COLUMN IF NOT EXISTS auto_generated boolean NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS context_items_seq_idx ON context_items (seq);
CREATE INDEX IF NOT EXISTS context_items_tenant_idx ON context_items (tenant_id, seq);

-- ---------------------------------------------------------------------------
-- Flagged feed — papers that passed screening, awaiting review, PER TENANT.
-- Durable so a restart never silently drops a pending paper (whose identity is
-- already in the global dedup guard and would otherwise never resurface).
--
-- The SAME paper flagged for N tenants is N rows: one fetched Paper (one id) is
-- screened against every tenant's context and gets an independent label/reason
-- per tenant. Hence the composite primary key (id, tenant_id).
--
-- Column set mirrors FlaggedPaper (= Paper + label/reason/flagged_at/reviewed).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS flagged_papers (
    id                  text        NOT NULL,
    tenant_id           text        NOT NULL DEFAULT 'default',
    title               text        NOT NULL,
    abstract            text,
    abstract_synthetic  boolean     NOT NULL DEFAULT false,
    authors             jsonb       NOT NULL DEFAULT '[]'::jsonb,
    source              text        NOT NULL,
    doi                 text,
    published_at        timestamptz,
    url                 text,
    pdf_url             text,
    pdf_local_path      text,
    thumbnail_local_path text,
    label               text        NOT NULL,
    reason              text        NOT NULL,
    keyword             text,
    -- Stage-1 cosine similarity for THIS tenant's match (screener.py's
    -- per-tenant fan-out), not the paper-level max. Null for rows flagged
    -- before this field existed.
    top_similarity      double precision,
    -- Stage-2 "would this enable a breakthrough for THIS tenant?" score (0-100),
    -- from the classifier; drives the discovery feed ordering. Null for rows
    -- flagged before this field existed or when the model omitted it.
    breakthrough_potential int,
    flagged_at          timestamptz NOT NULL DEFAULT now(),
    reviewed            boolean     NOT NULL DEFAULT false,
    -- Backend dismiss signal (flywheel, Step 6): the user saw the flag and
    -- rejected it. Dismissed rows are excluded from the feed by default but
    -- kept (until pruned) so the signal also lands in training_log.feedback.
    dismissed           boolean     NOT NULL DEFAULT false,
    dismissed_at        timestamptz,
    PRIMARY KEY (id, tenant_id)
);
-- Upgrade a pre-tenancy table: add tenant_id, then widen the PK (id) -> (id,
-- tenant_id). Both are no-ops on a fresh install (column present, PK already
-- composite). The column must exist before the PK swap and the index below.
ALTER TABLE flagged_papers ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'default';
ALTER TABLE flagged_papers ADD COLUMN IF NOT EXISTS dismissed boolean NOT NULL DEFAULT false;
ALTER TABLE flagged_papers ADD COLUMN IF NOT EXISTS dismissed_at timestamptz;
-- Idempotent add for databases created before `keyword`/`top_similarity`
-- existed (CREATE TABLE IF NOT EXISTS above only helps brand-new databases).
ALTER TABLE flagged_papers ADD COLUMN IF NOT EXISTS keyword text;
ALTER TABLE flagged_papers ADD COLUMN IF NOT EXISTS top_similarity double precision;
ALTER TABLE flagged_papers ADD COLUMN IF NOT EXISTS breakthrough_potential int;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'flagged_papers'::regclass AND contype = 'p'
          AND array_length(conkey, 1) = 1
    ) THEN
        ALTER TABLE flagged_papers DROP CONSTRAINT flagged_papers_pkey;
        ALTER TABLE flagged_papers ADD CONSTRAINT flagged_papers_pkey
            PRIMARY KEY (id, tenant_id);
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS flagged_papers_flagged_at_idx
    ON flagged_papers (flagged_at DESC);
CREATE INDEX IF NOT EXISTS flagged_papers_tenant_flagged_at_idx
    ON flagged_papers (tenant_id, flagged_at DESC);

-- ---------------------------------------------------------------------------
-- Archive — a snapshot copy taken when the user saves a flagged paper, PER
-- TENANT. Kept in its own table (mirroring the Redis design's separate archive
-- keys) so it is never touched by feed housekeeping. Composite PK for the same
-- (paper, tenant) reason as the flagged feed.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS archive_papers (
    id                  text        NOT NULL,
    tenant_id           text        NOT NULL DEFAULT 'default',
    title               text        NOT NULL,
    abstract            text,
    abstract_synthetic  boolean     NOT NULL DEFAULT false,
    authors             jsonb       NOT NULL DEFAULT '[]'::jsonb,
    source              text        NOT NULL,
    doi                 text,
    published_at        timestamptz,
    url                 text,
    pdf_url             text,
    pdf_local_path      text,
    thumbnail_local_path text,
    label               text        NOT NULL,
    reason              text        NOT NULL,
    keyword             text,
    top_similarity      double precision,
    breakthrough_potential int,
    flagged_at          timestamptz NOT NULL DEFAULT now(),
    reviewed            boolean     NOT NULL DEFAULT false,
    dismissed           boolean     NOT NULL DEFAULT false,
    dismissed_at        timestamptz,
    archived_at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (id, tenant_id)
);
ALTER TABLE archive_papers ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'default';
ALTER TABLE archive_papers ADD COLUMN IF NOT EXISTS dismissed boolean NOT NULL DEFAULT false;
ALTER TABLE archive_papers ADD COLUMN IF NOT EXISTS dismissed_at timestamptz;
-- Idempotent add for databases created before `keyword`/`top_similarity`
-- existed (CREATE TABLE IF NOT EXISTS above only helps brand-new databases).
ALTER TABLE archive_papers ADD COLUMN IF NOT EXISTS keyword text;
ALTER TABLE archive_papers ADD COLUMN IF NOT EXISTS top_similarity double precision;
ALTER TABLE archive_papers ADD COLUMN IF NOT EXISTS breakthrough_potential int;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'archive_papers'::regclass AND contype = 'p'
          AND array_length(conkey, 1) = 1
    ) THEN
        ALTER TABLE archive_papers DROP CONSTRAINT archive_papers_pkey;
        ALTER TABLE archive_papers ADD CONSTRAINT archive_papers_pkey
            PRIMARY KEY (id, tenant_id);
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS archive_papers_flagged_at_idx
    ON archive_papers (flagged_at DESC);
CREATE INDEX IF NOT EXISTS archive_papers_tenant_flagged_at_idx
    ON archive_papers (tenant_id, flagged_at DESC);

-- ---------------------------------------------------------------------------
-- Dedup guard — one row per seen paper identity (DOI or title hash). GLOBAL by
-- design: a paper is seen once for every tenant (central fetch), so this table
-- has NO tenant_id. Matches the Redis Set semantics (membership only).
-- first_seen drives the housekeeping age-out (SEEN_RETENTION_DAYS).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS seen_dois (
    dedup_key  text        PRIMARY KEY,
    first_seen timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Backfill guard — PER-TENANT claims for retrospective backfill (Step 5).
-- Backfill screens a candidate against ONE tenant's context, so it must never
-- write the global seen_dois guard (that would hide the paper from every other
-- tenant's forward screening — the "poisoning" bug in to-do/known-issues.md).
-- A row here means "this tenant's backfill already screened this identity";
-- the forward pipeline ignores this table entirely. Aged out by housekeeping
-- with the same retention as seen_dois.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS backfill_seen (
    dedup_key  text        NOT NULL,
    tenant_id  text        NOT NULL,
    first_seen timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (dedup_key, tenant_id)
);

-- ---------------------------------------------------------------------------
-- Per-tenant pipeline counters — DURABLE, unlike the global Redis metrics.
-- Deliberate: the backend runs continuously and per-tenant COGS visibility
-- (the ~$10/topic target in strategy/finances.md) must survive restarts and
-- Redis wipes. One row per (tenant, metric); increments are atomic upsert-adds.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tenant_metrics (
    tenant_id text   NOT NULL,
    metric    text   NOT NULL,
    value     bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, metric)
);

-- ---------------------------------------------------------------------------
-- Flywheel training data (Step 6) — the dataset that funds the local
-- fine-tuned classifier (strategy/finances.md / strategy/hardware.md).
--
-- training_corpora: content-hashed snapshots of each tenant's rendered context
-- corpus. Written once per distinct corpus version (it only changes when the
-- tenant edits context), so log rows can reference the EXACT Stage-2 input
-- without duplicating the corpus per classification.
--
-- training_log: one row per (paper, tenant) Stage-2 classification — flags AND
-- rule-discards — plus the user feedback signal (dismissed/saved) when it
-- arrives. NEVER pruned: unlike the flagged feed (a ring-buffered working
-- queue), this is the accumulating dataset.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS training_corpora (
    corpus_hash text        PRIMARY KEY,
    tenant_id   text        NOT NULL,
    content     text        NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS training_log (
    paper_id           text        NOT NULL,
    tenant_id          text        NOT NULL,
    title              text        NOT NULL,
    abstract           text,
    abstract_synthetic boolean     NOT NULL DEFAULT false,
    source             text        NOT NULL,
    doi                text,
    retrospective      boolean     NOT NULL DEFAULT false,
    corpus_hash        text,
    model              text,
    label              text        NOT NULL,
    reason             text        NOT NULL,
    -- True when the label fell in the tenant's discard rule — discards are
    -- training data too (the classifier said BACKGROUND and we agreed).
    discarded          boolean     NOT NULL DEFAULT false,
    top_similarity     double precision,
    -- Stage-2 breakthrough_potential (0-100) at classification time — training
    -- signal for a future local scorer. Null for rows logged before it existed.
    breakthrough_potential int,
    -- User relevance feedback: 'dismissed' (flag rejected) | 'saved' (archived).
    feedback           text,
    feedback_at        timestamptz,
    created_at         timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (paper_id, tenant_id)
);
ALTER TABLE training_log ADD COLUMN IF NOT EXISTS dedup_key text;
CREATE INDEX IF NOT EXISTS training_log_identity_idx ON training_log (tenant_id, dedup_key);
ALTER TABLE training_log ADD COLUMN IF NOT EXISTS breakthrough_potential int;
CREATE INDEX IF NOT EXISTS training_log_tenant_created_idx
    ON training_log (tenant_id, created_at DESC);


-- Academic UI: immutable screening evidence and independent reading notes.
ALTER TABLE flagged_papers ADD COLUMN IF NOT EXISTS matched_context jsonb NOT NULL DEFAULT '[]';
ALTER TABLE archive_papers ADD COLUMN IF NOT EXISTS matched_context jsonb NOT NULL DEFAULT '[]';
CREATE TABLE IF NOT EXISTS paper_notes (
    tenant_id text NOT NULL,
    paper_id text NOT NULL,
    note text NOT NULL DEFAULT '',
    PRIMARY KEY (tenant_id, paper_id)
);
-- The backend database role owns access; notes have no anonymous Data API policy.
ALTER TABLE paper_notes ENABLE ROW LEVEL SECURITY;

-- Nullable language metadata; unknown remains unknown.
ALTER TABLE flagged_papers ADD COLUMN IF NOT EXISTS language text;
ALTER TABLE archive_papers ADD COLUMN IF NOT EXISTS language text;
ALTER TABLE training_log ADD COLUMN IF NOT EXISTS language text;

ALTER TABLE tenants ADD COLUMN IF NOT EXISTS active boolean NOT NULL DEFAULT true;

-- New orphan writes are forbidden. NOT VALID leaves historical orphan rows
-- intact for operator review; it still enforces all new inserts/owner changes.
-- Offboarding is soft deactivation; RESTRICT preserves archive/training data.
DO $$
DECLARE tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['context_items', 'flagged_papers', 'archive_papers',
        'tenant_settings', 'tenant_metrics', 'backfill_seen', 'training_log', 'training_corpora']
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = tbl || '_tenant_fk'
                       AND conrelid = to_regclass(tbl)) THEN
            EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE RESTRICT NOT VALID', tbl, tbl || '_tenant_fk');
        END IF;
    END LOOP;
END $$;


CREATE TABLE IF NOT EXISTS screening_retry_queue (
    paper_id text NOT NULL,
    tenant_id text NOT NULL,
    paper jsonb NOT NULL,
    failure_stage text NOT NULL,
    occurrences int NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (paper_id, tenant_id)
);
ALTER TABLE screening_retry_queue ENABLE ROW LEVEL SECURITY;


-- Explicit human attribution; survives feed pruning through a small snapshot.
CREATE UNIQUE INDEX IF NOT EXISTS context_items_id_tenant_idx ON context_items (id, tenant_id);
CREATE TABLE IF NOT EXISTS context_evidence (
    context_id text NOT NULL,
    tenant_id text NOT NULL,
    paper_id text NOT NULL,
    relation text NOT NULL CHECK (relation IN ('supports', 'contradicts', 'uncertain')),
    explanation text NOT NULL,
    excerpt text,
    paper_title text NOT NULL,
    paper_doi text,
    attributed_by text NOT NULL DEFAULT 'user',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, context_id, paper_id),
    FOREIGN KEY (context_id, tenant_id) REFERENCES context_items (id, tenant_id) ON DELETE CASCADE
);
ALTER TABLE context_evidence ENABLE ROW LEVEL SECURITY;


CREATE TABLE IF NOT EXISTS relevance_feedback (
    tenant_id text NOT NULL,
    paper_id text NOT NULL,
    relevance text NOT NULL CHECK (relevance IN ('relevant', 'irrelevant', 'uncertain')),
    reason text NOT NULL,
    paper_title text NOT NULL,
    paper_doi text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, paper_id)
);
ALTER TABLE relevance_feedback ENABLE ROW LEVEL SECURITY;

-- New durable feature records also preserve valid tenant ownership.
DO $$
DECLARE tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['screening_retry_queue', 'relevance_feedback']
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = tbl || '_tenant_fk'
                       AND conrelid = to_regclass(tbl)) THEN
            EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE RESTRICT NOT VALID', tbl, tbl || '_tenant_fk');
        END IF;
    END LOOP;
END $$;

CREATE TABLE IF NOT EXISTS backfill_runs (tenant_id text NOT NULL REFERENCES tenants(id), id text NOT NULL, data jsonb NOT NULL, PRIMARY KEY (tenant_id,id));
CREATE TABLE IF NOT EXISTS classification_batches (
    id text PRIMARY KEY,
    submitted_at timestamptz NOT NULL DEFAULT now(),
    model text NOT NULL,
    status text NOT NULL DEFAULT 'pending',
    payload jsonb
);
CREATE INDEX IF NOT EXISTS classification_batches_pending
    ON classification_batches(submitted_at) WHERE status = 'pending';

ALTER TABLE training_log ADD COLUMN IF NOT EXISTS relevance text;
ALTER TABLE training_log ADD COLUMN IF NOT EXISTS relevance_reason text;
UPDATE training_log t SET relevance=f.relevance, relevance_reason=f.reason
FROM relevance_feedback f WHERE t.tenant_id=f.tenant_id AND t.paper_id=f.paper_id AND t.relevance IS NULL;
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS is_operator boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS tenant_source_criteria (
    tenant_id text PRIMARY KEY REFERENCES tenants(id),
    criteria jsonb NOT NULL
);
ALTER TABLE tenant_source_criteria ENABLE ROW LEVEL SECURITY;
CREATE TABLE IF NOT EXISTS digest_settings (
    tenant_id text PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    revision bigint NOT NULL,
    data jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS digest_windows (
    tenant_id text NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    window_end timestamptz NOT NULL,
    attempted_at timestamptz NOT NULL DEFAULT now(),
    status text NOT NULL DEFAULT 'uncertain',
    error text,
    PRIMARY KEY (tenant_id, window_end)
);

ALTER TABLE tenants ADD COLUMN IF NOT EXISTS disclosure_acknowledged_at timestamptz;
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS erasure_pending boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS anonymous_training_outcomes (
    label text NOT NULL, similarity double precision, model text
);
ALTER TABLE anonymous_training_outcomes ENABLE ROW LEVEL SECURITY;

CREATE TABLE IF NOT EXISTS workspace_invites (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code_hash text NOT NULL UNIQUE,
    note text NOT NULL,
    expires_at timestamptz NOT NULL,
    max_uses integer NOT NULL CHECK (max_uses > 0),
    uses integer NOT NULL DEFAULT 0 CHECK (uses BETWEEN 0 AND max_uses),
    revoked boolean NOT NULL DEFAULT false
);

ALTER TABLE tenants ADD COLUMN IF NOT EXISTS quota_overrides jsonb NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS workspace_usage (
    tenant_id text NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    day date NOT NULL,
    metric text NOT NULL,
    used bigint NOT NULL CHECK (used >= 0),
    PRIMARY KEY (tenant_id,day,metric)
);
CREATE TABLE IF NOT EXISTS quota_deferred (
    tenant_id text NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    paper_id text NOT NULL,
    paper jsonb NOT NULL,
    queued_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id,paper_id)
);

CREATE TABLE IF NOT EXISTS digest_verification_attempts (
    workspace_hash text NOT NULL,
    recipient_hash text NOT NULL,
    attempted_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS digest_verification_time ON digest_verification_attempts(attempted_at);
