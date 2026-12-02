-- Voice agent schema (PostgreSQL 14+). Idempotent: safe to run again.
-- Times in `slots` and `appointments` are local clinic time (Asia/Dhaka) without a zone, matching the CRM contract.
-- Everything else uses timestamptz. The pgvector part is optional: see db/schema_vector.sql.

CREATE TABLE IF NOT EXISTS customers (
    id          text PRIMARY KEY,
    name        text NOT NULL,
    phone       text NOT NULL,                       -- normalized, +8801...
    phone_key   text GENERATED ALWAYS AS (right(regexp_replace(phone, '\D', '', 'g'), 10)) STORED,
    email       text,
    account_id  text,
    tier        text,
    since       date NOT NULL DEFAULT current_date,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS customers_phone_key_idx ON customers (phone_key);

CREATE TABLE IF NOT EXISTS orders (
    ref          text PRIMARY KEY,
    customer_id  text NOT NULL REFERENCES customers (id),
    status       text NOT NULL,
    eta          text
);

CREATE SEQUENCE IF NOT EXISTS case_seq;
CREATE TABLE IF NOT EXISTS cases (
    id           text PRIMARY KEY,
    number       text NOT NULL UNIQUE,
    customer_id  text NOT NULL REFERENCES customers (id),
    subject      text NOT NULL,
    description  text NOT NULL DEFAULT '',
    status       text NOT NULL DEFAULT 'New',
    call_id      text,                               -- idempotency key of the call that created it
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS cases_call_id_uq ON cases (call_id) WHERE call_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS cases_customer_idx ON cases (customer_id);

CREATE TABLE IF NOT EXISTS case_notes (
    id          bigserial PRIMARY KEY,
    case_id     text NOT NULL REFERENCES cases (id),
    call_id     text NOT NULL,
    note        text NOT NULL,
    note_hash   text GENERATED ALWAYS AS (md5(note)) STORED,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (case_id, call_id, note_hash)             -- a replayed write never duplicates
);

CREATE TABLE IF NOT EXISTS slots (
    id        text PRIMARY KEY,
    service   text NOT NULL,
    start_at  timestamp NOT NULL,
    end_at    timestamp NOT NULL
);
CREATE INDEX IF NOT EXISTS slots_service_start_idx ON slots (service, start_at);

CREATE SEQUENCE IF NOT EXISTS appointment_seq;
CREATE TABLE IF NOT EXISTS appointments (
    id           text PRIMARY KEY,
    customer_id  text NOT NULL REFERENCES customers (id),
    slot_id      text REFERENCES slots (id),
    service      text NOT NULL,
    start_at     timestamp NOT NULL,
    end_at       timestamp,
    status       text NOT NULL DEFAULT 'booked',     -- booked | cancelled
    call_id      text,                               -- the call that booked it (idempotency key)
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS appointments_call_id_uq ON appointments (call_id) WHERE call_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS appointments_one_booking_per_slot ON appointments (slot_id) WHERE status = 'booked';
CREATE INDEX IF NOT EXISTS appointments_customer_idx ON appointments (customer_id);

CREATE TABLE IF NOT EXISTS calls (
    call_id         text PRIMARY KEY,
    started_at      timestamptz NOT NULL,
    duration_s      integer NOT NULL DEFAULT 0,
    caller_phone    text NOT NULL,
    customer_id     text,
    language        text NOT NULL DEFAULT 'bn',
    outcome         text NOT NULL,                   -- resolved | handoff | callback | abandoned | wrap-up dispositions
    summary         text NOT NULL DEFAULT '',
    intent          text,
    sentiment       real,
    handoff_reason  text,
    tools_used      text[] NOT NULL DEFAULT '{}',
    prompt_version  text NOT NULL DEFAULT 'v1',
    direction       text NOT NULL DEFAULT 'inbound',
    p50_s           real,
    stats           jsonb NOT NULL DEFAULT '{}',   -- turn latencies, tool and CRM failures, speech errors
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS calls_started_idx ON calls (started_at DESC);
CREATE INDEX IF NOT EXISTS calls_customer_idx ON calls (customer_id);

CREATE TABLE IF NOT EXISTS transcripts (
    call_id  text PRIMARY KEY REFERENCES calls (call_id) ON DELETE CASCADE,
    turns    jsonb NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS call_events (
    id       bigserial PRIMARY KEY,
    call_id  text NOT NULL,
    at       timestamptz NOT NULL DEFAULT now(),
    kind     text NOT NULL,                          -- tool, handoff, takeover, hold, ...
    data     jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS call_events_call_idx ON call_events (call_id, at);

CREATE TABLE IF NOT EXISTS live_calls (
    id          text PRIMARY KEY,
    name        text NOT NULL,
    intent      text NOT NULL,
    sentiment   real NOT NULL DEFAULT 0,
    human       boolean NOT NULL DEFAULT false,
    updated_at  timestamptz NOT NULL DEFAULT now()  -- rows older than a few minutes are treated as ended
);

CREATE TABLE IF NOT EXISTS reviews (
    call_id     text PRIMARY KEY,
    accuracy    smallint NOT NULL CHECK (accuracy BETWEEN 1 AND 5),
    tone        smallint NOT NULL CHECK (tone BETWEEN 1 AND 5),
    escalation  text NOT NULL,                       -- ok | late | unnecessary | missed
    defects     text[] NOT NULL DEFAULT '{}',
    comment     text NOT NULL DEFAULT '',
    reviewer    text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS kb_articles (
    id         text PRIMARY KEY,
    title      text NOT NULL,
    lang       text NOT NULL DEFAULT 'bn + en',
    status     text NOT NULL DEFAULT 'Draft',        -- Published | In review | Draft | Expired
    owner      text NOT NULL DEFAULT '',
    valid_to   date,
    spoken_bn  text NOT NULL DEFAULT '',
    spoken_en  text NOT NULL DEFAULT '',
    body       text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Retrieval chunks. Full-text search works without any extension; embeddings are added by db/schema_vector.sql.
CREATE TABLE IF NOT EXISTS kb_chunks (
    id          bigserial PRIMARY KEY,
    article_id  text NOT NULL REFERENCES kb_articles (id) ON DELETE CASCADE,
    ord         integer NOT NULL,
    text        text NOT NULL,
    tsv         tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED,
    UNIQUE (article_id, ord)
);
CREATE INDEX IF NOT EXISTS kb_chunks_tsv_idx ON kb_chunks USING gin (tsv);

CREATE TABLE IF NOT EXISTS unanswered_questions (
    id        bigserial PRIMARY KEY,
    call_id   text,
    question  text NOT NULL,
    at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_log (
    id      bigserial PRIMARY KEY,
    at      timestamptz NOT NULL DEFAULT now(),
    actor   text NOT NULL,
    action  text NOT NULL,
    target  text NOT NULL DEFAULT '',
    detail  jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS audit_log_at_idx ON audit_log (at DESC);

-- Durable retry queue for CRM writes (call logs). The idempotency key makes a double enqueue a no-op.
CREATE TABLE IF NOT EXISTS retry_queue (
    id               bigserial PRIMARY KEY,
    kind             text NOT NULL,                  -- log_call
    idempotency_key  text NOT NULL,
    payload          jsonb NOT NULL,
    status           text NOT NULL DEFAULT 'pending',-- pending | done | dead
    attempts         integer NOT NULL DEFAULT 0,
    next_attempt_at  timestamptz NOT NULL DEFAULT now(),
    last_error       text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (kind, idempotency_key)
);
CREATE INDEX IF NOT EXISTS retry_queue_due_idx ON retry_queue (next_attempt_at) WHERE status = 'pending';

-- Runtime switches shared by the API and the agent workers (for example kill_switch: route every new call to humans).
CREATE TABLE IF NOT EXISTS system_flags (
    key         text PRIMARY KEY,
    value       boolean NOT NULL,
    updated_by  text NOT NULL DEFAULT '',
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Outbound sync to outside CRMs (Frappe, Salesforce). Events are written in the same transaction as the change they describe, so a
-- crash or an outside outage never loses one and never touches a live call. The worker delivers each event to each sink separately.
CREATE TABLE IF NOT EXISTS sync_outbox (
    id          bigserial PRIMARY KEY,
    kind        text NOT NULL,           -- call.logged | case.created | case.status | case.note | appointment.booked | appointment.changed | appointment.cancelled | customer.saved
    entity      text NOT NULL,           -- what the event is about (case:K-1, appt:A-3, customer:C-1001, call:...): events of one entity are delivered in order
    payload     jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sync_outbox_entity_idx ON sync_outbox (entity, id);

CREATE TABLE IF NOT EXISTS sync_deliveries (
    outbox_id        bigint NOT NULL REFERENCES sync_outbox (id) ON DELETE CASCADE,
    sink             text NOT NULL,
    status           text NOT NULL DEFAULT 'pending',   -- pending | done | dead
    attempts         integer NOT NULL DEFAULT 0,
    next_attempt_at  timestamptz NOT NULL DEFAULT now(),
    last_error       text,
    note             text,                              -- why an event was skipped, or what was created
    delivered_at     timestamptz,
    PRIMARY KEY (outbox_id, sink)
);
CREATE INDEX IF NOT EXISTS sync_deliveries_due_idx ON sync_deliveries (sink, next_attempt_at) WHERE status = 'pending';

-- Which record in the outside system matches ours. external_id '' means "deliberately not synced" (for example no matching contact).
CREATE TABLE IF NOT EXISTS sync_links (
    sink         text NOT NULL,
    entity       text NOT NULL,
    external_id  text NOT NULL,
    PRIMARY KEY (sink, entity)
);

-- Outbound calls placed from the console. Kept in the database (not in the API process) so several API processes can serve the same
-- calls and a restart forgets nothing. A number can have one active call at a time.
CREATE TABLE IF NOT EXISTS dialer_calls (
    id            text PRIMARY KEY,
    to_number     text NOT NULL,
    from_number   text NOT NULL,
    mode          text NOT NULL,                      -- ai | human
    customer_id   text,
    started_at    timestamptz NOT NULL,
    state         text NOT NULL DEFAULT 'dialing',    -- dialing | connected | wrap | ended
    held          boolean NOT NULL DEFAULT false,
    connected_at  timestamptz,
    ended_at      timestamptz,
    disposition   text,
    note          text NOT NULL DEFAULT '',
    actor         text NOT NULL DEFAULT '',
    room          text NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS dialer_calls_one_active_per_number ON dialer_calls (to_number) WHERE state IN ('dialing', 'connected');
CREATE INDEX IF NOT EXISTS dialer_calls_started_idx ON dialer_calls (started_at DESC);

-- Verification codes texted, per phone number (last ten digits), for the cross-call limit in agent/otp_limit.py. Rows older than three days are cleared as new ones arrive.
CREATE TABLE IF NOT EXISTS otp_sends (
    id         bigserial PRIMARY KEY,
    phone_key  text NOT NULL,
    sent_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS otp_sends_key_idx ON otp_sends (phone_key, sent_at);

-- Console settings (numbered versions; the newest is live) and the encrypted keys of outside services.
CREATE TABLE IF NOT EXISTS app_settings_versions (
    id    bigserial PRIMARY KEY,
    data  jsonb NOT NULL,
    by    text NOT NULL,
    note  text NOT NULL DEFAULT '',
    at    timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS app_secrets (
    name        text PRIMARY KEY,
    value_enc   text NOT NULL,                       -- Fernet token; the key is APP_SECRET_KEY, never stored here
    updated_by  text NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- People who sign in to the console: one account each, a role, a scrypt password hash. Sessions keep only a hash of the token.
CREATE TABLE IF NOT EXISTS app_users (
    id            bigserial PRIMARY KEY,
    username      text NOT NULL,
    name          text NOT NULL,
    role          text NOT NULL CHECK (role IN ('viewer', 'qa', 'supervisor', 'admin')),
    pw_hash       text NOT NULL,
    active        boolean NOT NULL DEFAULT true,
    failed        integer NOT NULL DEFAULT 0,
    locked_until  timestamptz,
    last_login    timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS app_users_username_uq ON app_users (lower(username));
CREATE TABLE IF NOT EXISTS app_sessions (
    token_hash  text PRIMARY KEY,
    user_id     bigint NOT NULL REFERENCES app_users (id) ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS app_sessions_user_idx ON app_sessions (user_id);

-- Live calls also carry when the call started and the last turns spoken, for the Live calls page and the Dialer.
ALTER TABLE live_calls ADD COLUMN IF NOT EXISTS started_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE live_calls ADD COLUMN IF NOT EXISTS turns jsonb NOT NULL DEFAULT '[]';
ALTER TABLE live_calls ADD COLUMN IF NOT EXISTS room text NOT NULL DEFAULT '';   -- the LiveKit room, so the console can listen in, take over or send a note

-- Calls a reviewer marked as good examples to rehearse: they become scenarios the agent is tested against.
CREATE TABLE IF NOT EXISTS test_set (
    call_id   text PRIMARY KEY,
    added_by  text NOT NULL,
    note      text NOT NULL DEFAULT '',
    added_at  timestamptz NOT NULL DEFAULT now()
);

-- Where each call's recording is kept (the object in your storage bucket); the audio itself is never in the database.
CREATE TABLE IF NOT EXISTS call_recordings (
    call_id     text PRIMARY KEY,
    object_key  text NOT NULL,
    egress_id   text NOT NULL DEFAULT '',
    started_at  timestamptz NOT NULL DEFAULT now()
);

-- Phone lines managed from the console. Carrier passwords are not here: they are encrypted in app_secrets (SIPLINE_<id>_PASS).
CREATE TABLE IF NOT EXISTS phone_lines (
    id                 bigserial PRIMARY KEY,
    kind               text NOT NULL CHECK (kind IN ('inbound', 'outbound')),
    name               text NOT NULL,
    caller_id          text NOT NULL DEFAULT '',
    address            text NOT NULL DEFAULT '',
    numbers            text[] NOT NULL DEFAULT '{}',
    allowed_addresses  text[] NOT NULL DEFAULT '{}',
    username           text NOT NULL DEFAULT '',
    priority           integer NOT NULL DEFAULT 1,
    enabled            boolean NOT NULL DEFAULT true,
    trunk_id           text NOT NULL DEFAULT '',
    rule_id            text NOT NULL DEFAULT '',
    note               text NOT NULL DEFAULT '',
    updated_by         text NOT NULL DEFAULT '',
    updated_at         timestamptz NOT NULL DEFAULT now()
);
-- Every outbound dial attempt through a trunk, so a failing line can be seen. outcome: answered | unanswered | line
CREATE TABLE IF NOT EXISTS line_attempts (
    id        bigserial PRIMARY KEY,
    trunk_id  text NOT NULL,
    outcome   text NOT NULL,
    error     text NOT NULL DEFAULT '',
    at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS line_attempts_trunk_idx ON line_attempts (trunk_id, at DESC);
