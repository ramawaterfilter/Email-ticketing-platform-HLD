# Rama Support Desk: Low-Level Design

This document describes the implementation in this repository, as of 29 December 2026, including ticketing, Gmail integration, SLA management, AI drafts, knowledge retrieval, Shopify context, reporting, and audit logging. It complements [HLD.md](HLD.md) and supersedes [LLD-phase1.md](LLD-phase1.md) as the consolidated implementation reference. Differences between earlier intentions and current behavior are listed at the end.

## 1. Runtime architecture

The application is a modular monolith with two Python processes sharing one PostgreSQL database: an HTTP API and a scheduled worker. There is no Redis, message broker, or separate AI service. Pending suggestion rows act as a small database-backed work list.

```mermaid
flowchart LR
    Browser[React browser app] --> Caddy[Caddy: static files and API proxy]
    Caddy --> API[FastAPI]
    API --> DB[(PostgreSQL 17 + pgvector)]
    Worker[Python worker] --> DB
    API --> Google[Google OAuth and Gmail]
    Worker --> Google
    Worker --> LLM[Anthropic or OpenAI-compatible provider]
    API --> LLM
    Worker --> Shopify[Shopify Admin API]
    Worker --> Alerts[Gmail and Google Chat alerts]
```

| Layer | Implementation | Responsibility |
|---|---|---|
| Browser | React, TypeScript, Vite, Mantine | Ticket workspace and administrative screens |
| Browser data | TanStack Query, `src/api.ts` | Fetching, polling, caching, errors |
| HTTP API | FastAPI, Pydantic | Authentication, authorization, validation, orchestration |
| Persistence | SQLAlchemy 2, psycopg, Alembic | Relational storage and schema migrations |
| Retrieval | PostgreSQL full-text functions and pgvector | Past-ticket matching and KB passage retrieval |
| Background execution | `app.worker` | Mail ingestion, SLA checks, draft generation, embeddings, reconciliation |
| Edge | Caddy | Serve SPA, proxy `/api/*`, terminate HTTPS when configured |

Most application functions are synchronous. FastAPI runs synchronous handlers in its thread pool; Google sign-in uses async handlers and moves synchronous login database work into a thread pool.

## 2. Modules and interfaces

All backend paths below are relative to `backend/app/`.

| Module | Main entry points | Responsibility |
|---|---|---|
| `main.py` | `app`, `api` | Router assembly, sessions, application errors, health, metrics |
| `auth.py` | `resolve_login`, `current_user`, `require_role`, `require_desk_header` | Google login, active-user checks, role gates, mutation header validation |
| `db.py` | `SessionLocal`, `get_db` | Engine with connection pre-ping and scoped SQLAlchemy sessions |
| `models.py`, `schemas.py` | ORM entities and Pydantic models | Persistence and request/response contracts |
| `api/tickets.py` | `list_tickets`, `_visible`, `update_ticket`, `reply` | Inbox queries, ticket visibility, edits, notes, replies, attachments, draft feedback |
| `api/admin.py` | Store/user/settings/audit routes | Administration and AI configuration |
| `api/mailboxes.py` | OAuth, activation, address mapping, import, check, removal routes | Connected support accounts; any number can be connected |
| `gmail/client.py` | `GmailClient` protocol, `client_for` | Gmail API adapter; replaceable with a fake in tests |
| `gmail/mime.py` | `parse_message` | Decode message bodies, headers, recipients, and attachment metadata |
| `gmail/ingest.py` | `ingest` | Classification, thread association, ticket creation/reopening, assignment, draft enqueueing |
| `gmail/sync.py` | `sync_mailbox`, `backfill_mailbox`, `reconcile_mailbox`, `_ingest_all` | Incremental import and recovery; one unreadable mail is skipped and reported, not retried forever |
| `gmail/send.py` | `send_reply`, `retry_reply` | Persist outbound intent, construct MIME, send, update ticket |
| `tickets/assignment.py` | `pick_assignee` | Capacity-aware assignment with candidate row locks |
| `tickets/sla.py` | `add_business_minutes`, `business_minutes_between`, transition hooks | Business calendars and ticket deadlines |
| `tickets/escalation.py` | `escalate`, `check_mailbox_health` | Alerts, automatic closure, stale-sync detection |
| `llm.py` | `Suggester` protocol, `build_prompt`, `generate_suggestion`, `summarize_thread`, `kb_question_prompt`, `_openai_chat` | Provider abstraction, context assembly, structured drafts, thread summaries, policy chat |
| `kb_index.py` | `reindex_document`, `embed_pending_chunks`, `retrieve`, `embedding_problem` | KB chunk lifecycle, semantic retrieval, check of the embedding settings before they are saved |
| `shopify.py` | `ShopifyProvider` protocol, `shopify_for` | Store-specific customer order lookup |
| `webfetch.py`, `crypto.py`, `audit.py`, `alerts.py` | Supporting functions | URL document import, secret encryption, administrative history, notification delivery |

Handlers and workflow functions explicitly commit their changes. `get_db` supplies a session; it does not automatically commit each request. There is no repository abstraction or centralized `tickets/service.py` in the current implementation.

## 3. Data design

Most entities use bigint identity primary keys. Ticket numbers use a separate sequence starting at 10000. Times use timezone-aware database timestamps; business-calendar calculations convert to the configured timezone. Email identity fields use PostgreSQL `citext`; structured metadata uses `jsonb`.

| Entity | Key fields | Relationships and rules |
|---|---|---|
| `store` | `name`, `is_active`, `signature_text`, `ai_guidance`, `shopify_domain`, `shopify_token_enc` | Unique case-insensitive name; store-specific reply and AI configuration |
| `app_user` | `email`, `google_sub`, `role`, `is_active`, `is_available`, `max_open_tickets`, `last_assigned_at` | Unique email and Google subject; role is admin, manager, or executive |
| `user_store` | `user_id`, `store_id` | Composite primary key; no rows means unrestricted store membership |
| `mailbox` | `google_email`, `refresh_token_enc`, `status`, `last_history_id`, `last_sync_at`, `backfill_days`, `backfilled_at`, `health_alerted_at` | Unique Google email; status pending, active, error, or disabled |
| `support_address` | `address`, `mailbox_id`, `store_id`, `is_default`, `display_name` | Address unique per mailbox; incoming recipient resolves the store; an address without a store, or no match, falls back to the mailbox default |
| `customer` | `email`, `name`, `first_seen_at` | Unique customer email, shared across stores |
| `ticket` | `number`, store/mailbox/address/customer IDs, `gmail_thread_id`, `subject`, `queue`, `status`, `priority`, `assignee_id`, `tags` | One Gmail thread can have multiple historical tickets; newest ticket selected during ingestion |
| `message` | `ticket_id`, `mailbox_id`, `direction`, Gmail/RFC IDs, recipients, bodies, headers, author, send state | Unique `(mailbox_id, gmail_message_id)` and unique nullable `client_request_id` |
| `attachment` | `message_id`, `filename`, `mime_type`, `size_bytes`, `gmail_attachment_id`, `content_id` | Metadata stored locally; bytes fetched from Gmail on demand |
| `ticket_event` | `ticket_id`, `actor_user_id`, `type`, `data`, `created_at` | Application-level append-only ticket history; null actor means system |
| `sync_run` | `mailbox_id`, `kind`, start/end, `status`, counters, `error` | Operational history for incremental/full/reconciliation imports |
| `sla_policy` | `store_id`, first/next response minutes, resolution minutes | Store-specific override; null store is default-policy convention |
| `setting` | `key`, `value` | JSON configuration: calendar, SLA enablement, alerts, assignment, LLM |
| `audit_log` | actor, action, target type/ID, summary, data, timestamp | System-wide administrative changes; secrets excluded from audit payloads |
| `kb_document` | optional `store_id`, title, filename, source URL, text, active flag, creator | Null store means shared document; source URL permits refresh |
| `kb_chunk` | document/store IDs, title, ordinal, body, embedding, model | Denormalized store scope; null embedding means indexing work remains |
| `suggestion` | message/ticket/store IDs, status, model, classifications, draft, document references, error, attempts, rating, final text | One row per inbound message; pending, ready, or failed |
| `ticket_summary` | `ticket_id`, `last_message_id`, `bullets`, `model`, `created_at` | One AI summary per ticket; current until a newer mail joins the thread |
| `canned_response` | optional store ID, title, body, active flag, creator | Shared or store-specific saved response |

Ticket SLA fields are `awaiting_reply_since`, `reply_due_at`, `resolution_due_at`, `resolution_remaining_min`, `first_responded_at`, `resolved_at`, `closed_at`, and warning/breach timestamps. `delivery_failed` records bounces; `previous_ticket_id` links a new ticket to an older closed conversation.

```mermaid
erDiagram
    APP_USER ||--o{ USER_STORE : membership
    STORE ||--o{ USER_STORE : membership
    MAILBOX ||--o{ SUPPORT_ADDRESS : receives
    STORE ||--o{ SUPPORT_ADDRESS : maps
    MAILBOX ||--o{ TICKET : imports
    STORE ||--o{ TICKET : owns
    CUSTOMER ||--o{ TICKET : opens
    APP_USER o|--o{ TICKET : assigned
    TICKET ||--o{ MESSAGE : contains
    MESSAGE ||--o{ ATTACHMENT : contains
    TICKET ||--o{ TICKET_EVENT : records
    MESSAGE ||--o| SUGGESTION : draft
    TICKET ||--o| TICKET_SUMMARY : summarises
    STORE o|--o{ KB_DOCUMENT : scopes
    KB_DOCUMENT ||--o{ KB_CHUNK : splits
```

Database checks constrain user roles, mailbox status, ticket queue/status/priority, message direction, and suggestion status. Foreign-key deletion policies preserve core ticket references while cascading dependent message/attachment data where defined. Consult `models.py` and Alembic migrations for exact column defaults, indexes, and deletion rules; application conventions such as one default address are not all database constraints.

## 4. Gmail ingestion flow

1. An administrator connects a mailbox through Google OAuth, which always asks which account to use. The application stores its encrypted refresh token, discovers sending addresses, and creates the desk label. Reconnecting an account keeps its sync position and status, and revives one in `error`.
2. The administrator maps support addresses to stores and activates the mailbox. A default address mapping is required by activation logic.
3. The worker attempts a PostgreSQL advisory lock for each active mailbox, using namespace `4711` and the mailbox ID. If acquired, it runs incremental sync first and then, while an import is pending, the next batch of older mail (`DESK_IMPORT_PER_MINUTE`, default 100), so an import never delays fresh mail.
4. Incremental sync reads the mailbox's current history ID, then requests message IDs since `last_history_id`; an expired history cursor triggers a full import over the configured reconciliation window.
5. Each unseen message is fetched and parsed. `DRAFT` and `CHAT` messages, and mail deleted before it could be fetched, are skipped. `SENT` means outbound; otherwise direction is inbound. A mail that cannot be stored is logged, noted on the run, and passed over; network, quota, and database failures stop the pass, which is retried from the same cursor.
6. Recipient matching against support addresses determines the store, with mailbox default fallback. Spam enters `spam`; bounce/automatic/bulk messages are classified separately; ordinary mail enters `customer`.
7. Ingestion selects the newest ticket for `(mailbox_id, gmail_thread_id)`, creates or reopens as required, and stores the message plus attachment metadata. Eligible customer activity updates SLA/assignment and can insert a pending suggestion.
8. Each message transaction commits before the best-effort Gmail label call. Label failures can be repaired by reconciliation.
9. When all listed IDs are processed, the history ID read in step 4 becomes the new cursor, together with the sync timestamp and run outcome.

```mermaid
sequenceDiagram
    participant W as Worker
    participant G as Gmail
    participant I as Ingestion
    participant D as PostgreSQL
    W->>D: Attempt mailbox advisory lock
    W->>G: Read profile history ID
    W->>G: List history IDs since the cursor
    loop Unseen message
        W->>G: Fetch full message
        W->>I: Parse and ingest
        I->>D: Ticket, message, attachments, events, optional suggestion
        W->>D: Commit
        W->>G: Apply Desk/Ticketed label
    end
    W->>D: Save cursor and sync result
    W->>G: Next batch of older mail, if an import is pending
```

Reconciliation lists normal and spam messages within the configured window, compares Gmail IDs against local message IDs, imports missing messages, and reapplies missing desk labels. `sync_run` records counts and errors. Revoked access changes the mailbox to `error`; a Gmail rate limit leaves it active and is retried, as are other failures. Administrators can import up to 365 days of older mail, run the check by hand, pause and resume an account, or remove it together with its tickets.

## 5. Ticket lifecycle and assignment

Queues are `customer`, `other`, and `spam`. Statuses are `new`, `open`, `waiting_customer`, `resolved`, and `closed`. Priorities are `low`, `normal`, `high`, and `urgent`.

| Trigger | Implemented result |
|---|---|
| New thread | Create ticket with status `new`; customer activity can assign it and start SLA clocks |
| Customer activity on waiting/resolved/recently closed ticket | Reopen to `open`, clear resolved/closed timestamps, update clocks |
| Activity on ticket closed more than 30 days ago | Create a new ticket linked through `previous_ticket_id` |
| Successful reply through the desk | `waiting_customer`, or `resolved` when `then=resolve` |
| Outbound message imported from Gmail | Records response activity; changes new/open customer ticket to `waiting_customer` |
| Bounce on customer ticket | Set `delivery_failed`; reopen waiting/resolved/closed tickets |
| Resolved for seven days | Worker moves ticket to `closed` |
| Manual status edit | API sets requested validated status and invokes the status SLA hook |

These are workflow rules, rather than a strictly enforced transition graph: the ticket patch schema permits every declared status. Opening a ticket view does not itself move it from `new` to `open`.

Automatic assignment selects active, available executives whose store membership permits the ticket and whose workload is below `max_open_tickets`. Workload counts `new`, `open`, and `waiting_customer` tickets. Candidate user rows are locked using `FOR UPDATE`.

The `assignment` setting can disable assignment or choose `least_loaded` (load, then oldest assignment) or `round_robin` (oldest assignment, then load). No eligible executive leaves the ticket unassigned. Executives can take tickets themselves; managers/admins can assign others or clear assignment.

## 6. Reply transaction and API contract

`POST /api/v1/tickets/{ticket_id}/replies` accepts:

```json
{
  "body_text": "Your replacement has been arranged.",
  "cc": [],
  "client_request_id": "a-unique-request-id",
  "last_seen_message_id": 123,
  "then": "wait"
}
```

`body_text` allows 1–50,000 characters; CC allows up to 20 entries; request IDs allow 8–100 characters. `then` is `wait` or `resolve`. The newest inbound message is compared with `last_seen_message_id` when supplied; a newer message produces HTTP 409 with code `stale`.

Send sequence:

1. Look up `client_request_id`; an existing row is returned for repeated requests.
2. Check the optional stale-message guard and resolve the sender address, display name, customer email, signature, and thread headers.
3. Insert an outbound message with `send_status=sending` and commit before contacting Gmail.
4. Build plain-text MIME with `In-Reply-To`, `References`, and `X-Desk-Request-Id`; call Gmail with the thread ID.
5. On success, store Gmail identifiers and sent timestamp, attempt labeling, update ticket/SLA state, save final text against the suggestion, add a reply event, and commit.
6. On exception, mark the row `failed` and return HTTP 502 with code `send_failed`. The retry endpoint accepts only failed rows.

With safe mode on (`setting.alerts.block_customer_email`), replies are refused with HTTP 403 before anything is stored.

This records send intent durably and deduplicates ordinary repeated requests. Gmail and PostgreSQL do not share a transaction; ambiguous delivery and concurrency limitations are described in section 12.

## 7. SLA computation and escalation

`BusinessHours` contains a timezone, weekday time windows, and holiday dates. `add_business_minutes(start, minutes, calendar)` walks business windows and returns a UTC deadline. `business_minutes_between` measures remaining business time.

The default calendar is Monday–Saturday, 10:00–19:00, Asia/Kolkata. Default targets are 240 business minutes for first response, 480 for subsequent response, and 2880 for resolution. A store policy overrides the default policy. A master setting disables clock arming and SLA alerts.

| Event | Clock behavior |
|---|---|
| New customer ticket | Start resolution deadline and first-response deadline |
| Additional unanswered customer message | Preserve `awaiting_reply_since`; calculate deadline from that original pending time |
| Customer replies while waiting | Restore banked resolution minutes and start reply deadline |
| Customer reopens resolved/closed ticket | Start a fresh resolution cycle |
| Agent replies through desk | Clear reply deadline; pause resolution and save remaining minutes |
| Agent replies and resolves | Clear reply and resolution clocks |
| Manual resolve/close | Clear reply and resolution clocks |

The escalation pass warns the assignee within 30 business minutes of reply due time, alerts managers on reply/resolution breach, and alerts for customer tickets unassigned for 15 elapsed minutes. Timestamp fields or ticket events suppress repeat alerts during ordinary single-worker operation. Mailbox-health checks alert administrators after 10 minutes without a successful sync. `mute_alert_emails` in the alerts setting suppresses every alert email; the Google Chat webhook still posts.

## 8. AI drafts and knowledge retrieval

The `Suggester` protocol has Anthropic and OpenAI-compatible implementations. Provider settings are stored under `setting.llm`, with encrypted credentials; environment configuration supports fallback. The draft workflow requires an agent to choose and send the response. An optional setting allows AI priority changes while the ticket still has default `normal` priority.

```mermaid
flowchart TD
    Inbound[Inbound customer message] --> Pending[Suggestion: pending]
    Open[Open ticket without an existing draft] --> Pending
    Pending --> Worker[Worker takes pending rows, newest first, three at a time]
    Worker --> Prompt[Build prompt]
    KB[Store and shared KB] --> Prompt
    Thread[Recent thread text] --> Prompt
    Orders[Customer Shopify orders] --> Prompt
    Past[Same-store resolved ticket examples] --> Prompt
    Prompt --> Provider[Configured LLM]
    Provider --> Result{Generation result}
    Result --> Ready[ready: draft and classifications]
    Result --> Failed[failed: recorded error]
    Ready --> Review[Agent edits and sends]
```

Prompt assembly uses:

- Store guidance and store/shared policies. Whole-KB fallback has a 60,000-character policy-text budget.
- Recent thread content bounded to 20,000 characters.
- When embeddings are configured, the nearest chunks of active KB documents ranked by cosine distance (24 unless the admin sets another number, with a budget of 500 characters per passage); failure or no usable results falls back to whole-KB context.
- Up to five Shopify orders for the ticket customer's email from the ticket store. Lookup failure does not block the draft.
- Up to five same-store resolved/closed tickets matched by PostgreSQL full-text ranking of subjects, with bounded question/answer examples and an approximate 8,000-character budget.

The structured result stores category, priority, sentiment, language, summary, suggested reply, missing information, model, and document references. Generation increments attempts and commits `ready` or `failed`; failed rows are not automatically selected again by the pending-only loop. When the provider's usage limit is used up (HTTP 429) the row stays `pending` and drafting rests for five minutes. With `setting.llm.draft_every_mail` off, new mail queues no draft; opening a ticket does, and the AI priority then appears only at that point. Feedback records helpful/unhelpful rating and the actual sent text.

Most of a reasoning model's response time is hidden thinking, so by default (`setting.llm.fast`) it is kept short where the provider has a known switch: `reasoning_effort=low` for OpenAI, thinking disabled for NVIDIA. Options a model refuses, and the `max_tokens`/`max_completion_tokens` difference, are detected from the provider's error and remembered. A quick draft or summary that contains a number absent from its source is generated again with full thinking. This catches invented numbers only, not other mistakes.

`POST /tickets/{id}/summary` returns two to six bullets about the whole thread. The result is saved and reused until a newer mail joins the thread. Internal notes and replies that were not sent are never included.

KB documents support pasted text, file extraction, and URL import/refresh. Documents are split at blank lines: short paragraphs are joined up to 500 characters, a heading stays with the text below it, and only a paragraph over 1,000 characters is cut (150-character overlap). Documents stored before a chunking change keep their old chunks until Reindex is pressed on the Knowledge base page. Each worker pass selects up to 200 unembedded chunks and sends batches of 64 to the embedding provider. Text-preserving refresh retains existing embeddings. A vector counts only for the model that produced it: after the embedding model changes, retrieval ignores the old vectors and the worker embeds the chunks again. Saving AI settings runs the embedding model once and refuses settings under which it fails. The policy-question helper searches the whole KB and streams its answer, with the question placed after the passages; quick answers and quick drafts use temperature 0 where the model allows it, unless the admin sets a temperature on the AI assistant page (the output limit is set there too); ticket draft retrieval is scoped to the ticket store plus shared chunks.

## 9. HTTP surface

Base path: `/api/v1`. The complete schema is [backend/openapi.json](../backend/openapi.json); generated frontend types are in [api-schema.d.ts](../frontend/src/api-schema.d.ts).

| Area | Representative routes | Access |
|---|---|---|
| Session | `GET /auth/google/login`, `GET /auth/google/callback`, `POST /auth/logout`, `GET/PATCH /me` | Login callbacks; authenticated self-service |
| Tickets | `GET /tickets`, `GET /ticket-accounts`, `GET/PATCH /tickets/{id}`, `POST /tickets/{id}/summary` | Signed-in user; executive ticket queries enforce store scope |
| Messages | `POST /tickets/{id}/notes`, `POST /tickets/{id}/replies`, `POST /tickets/{id}/replies/{message_id}/retry` | Ticket visibility; assignment has additional role rules |
| Attachments | `GET /attachments/{id}` | Parent ticket visibility checked before Gmail fetch |
| Drafts | `GET /tickets/{id}/suggestion`, `POST /tickets/{id}/suggestion/{suggestion_id}/rating` | Ticket visibility |
| Mailboxes | List/detail/update/delete, `/mailboxes/connect`, `/mailboxes/oauth/callback`, `POST /mailboxes/{id}/reconcile`, `POST /mailboxes/{id}/import` | Admin |
| Address mapping | `GET /support-addresses`, `PATCH /support-addresses/{id}` | Admin |
| Stores/users | `GET/POST /stores`, `PATCH /stores/{id}`, `GET/POST /users`, `PATCH /users/{id}` | Store reads signed-in; user list manager/admin; administration admin |
| SLA/settings | `/sla-policies`, `/settings/business-hours`, `/settings/sla-enabled`, `/settings/alerts`, `/settings/assignment`, `/settings/llm`, `/settings/llm/test` | Admin |
| KB | `/kb`, `/kb/upload`, `/kb/from-url`, `/kb/reindex`, `/kb/{id}/refresh`, `/kb/ask`, `/kb/ask/stream` | Signed-in reading/questions; admin document mutation |
| Saved replies | `GET/POST /canned`, `PATCH/DELETE /canned/{id}` | Signed-in reads; admin mutation |
| Management | `GET /dashboard`, `GET /reports`, `GET /reports/executives` | Manager/admin |
| Audit | `GET /audit` | Admin |
| Health | `GET /healthz`, `GET /health/sync`; `GET /sync-status` for the header indicator | Monitoring endpoints; sync status needs a signed-in user |

Ticket lists use keyset pagination ordered by received time, newest first, then ID. Received time is Gmail's own timestamp of the latest customer mail, or the ticket's creation time if there is none. The cursor encodes that time and the ticket ID; default page size is 50 and maximum is 100. Filters include view, queue, status, store, assignee, email account, priority, received date range, SLA, and search. Inbox search uses case-insensitive subject/customer-email matching and exact ticket-number matching; past-ticket AI retrieval separately uses full-text ranking.

Application errors have shape `{"detail":"...","code":"..."}`. Common cases include 401 inactive/missing session, 403 role/header rejection, 404 unavailable ticket/resource, 409 stale or non-retryable reply, and 502 send failure. FastAPI validation errors retain its validation response format.

## 10. Authentication and browser state

Google sign-in requires a verified email, an allowed Workspace hosted domain, and a pre-approved active user. The configured bootstrap administrator can be created at first login. Stored Google subject prevents silently binding a recreated account to an existing identity.

Sessions use a signed `desk_session` cookie with a 12-hour lifetime, SameSite=Lax, and HTTPS-only outside development. The session stores the user ID; each authenticated request reloads the user so deactivation takes effect on subsequent requests. Mutations require `X-Requested-With: desk`.

The browser loads `/me` before showing the workspace. Admin/manager navigation is role-dependent, while backend dependencies provide authorization. `api.ts` supplies the mutation header and converts non-success responses into `ApiError`.

| Browser state | Refresh behavior |
|---|---|
| Inbox | Poll every 20 seconds |
| Ticket detail | Poll every 15 seconds |
| Manager dashboard | Poll every 30 seconds |
| Pending suggestion | Poll every 2 seconds while status is pending |
| Thread summary | Requested on opening a ticket and again when a mail joins the thread |
| Header sync indicator | Poll every 30 seconds |
| Sign-out | Full page reload clears in-memory query state |

A store switcher in the header scopes the inbox, board, and reports; the choice is kept in local storage. Pages include Inbox, TicketView, Board, Reports, Stores, Users, Emails, Sla, Ai, Kb, Canned, Team, and AuditLog. `PolicyChat` provides the shared policy helper. Development builds include Agentation.

## 11. Worker, deployment, and verification

The worker runs two loops in separate threads. The main loop performs sync, SLA/health checks, and daily reconciliation, then sleeps for 60 seconds. The AI loop writes pending drafts (up to eight per round, three at a time) and pending embeddings, then sleeps for 3 seconds, so slow provider calls do not delay mail. The effective cycle is processing duration plus sleep; this is not a fixed-rate scheduler. Reconciliation is due from 02:00 Asia/Kolkata, and the last-run date is held in memory.

Docker Compose runs PostgreSQL with pgvector, the API, worker, and Caddy under the `app` profile. The API applies migrations at startup; worker/web wait for API health. PostgreSQL data and Caddy certificate data use named volumes. The optional monitoring profile supplies Prometheus, Grafana, cAdvisor, and node-exporter.

`/healthz` checks database connectivity. `/health/sync` returns 503 when active mailboxes are stale beyond ten minutes. Prometheus metrics are at application-root `/metrics`, intended for the internal Docker network; Caddy proxies `/api/*`. Production startup rejects a missing token encryption key, short session secret, or enabled development login.

Existing validation is organized in `backend/tests/test_m1.py` through `test_m5.py`, Phase 2 tests `test_p2.py` through `test_p7.py`, `test_sla.py`, and `test_metrics.py`. Integration tests use a dedicated PostgreSQL test database and replace external services with fakes. Frontend validation is `npm run build`, which runs TypeScript checks and a Vite build.

## 12. Implementation differences and design limits

These details matter when interpreting reliability claims in the earlier design:

1. **Status ownership is distributed.** Ticket handlers, Gmail ingestion/sending, and escalation directly update status. The earlier proposed centralized ticket service is absent, and manual transitions are not restricted by a state machine.
2. **Send recovery is incomplete.** Outbound MIME carries `X-Desk-Request-Id`, but ingestion does not currently use it to reconcile a sent Gmail message with a pre-existing `sending` row. A send exception is immediately retryable as `failed`, even when remote acceptance is ambiguous. Exactly-once external delivery is therefore not guaranteed. Concurrent initial requests can also reach the unique request-ID constraint without an explicit conflict-recovery handler.
3. **Unstorable mail needs a person.** A mail that cannot be stored is skipped and reported on the sync run and after a manual check. The daily reconciliation tries it again, but there is no separate queue for such mail.
4. **Only mailbox work has advisory locking.** Suggestion selection does not claim rows with a lock or processing state. SLA/embedding work has no equivalent global claim. Run one worker process unless these paths gain concurrency coordination.
5. **Some ingestion paths differ from the original rules.** Automatic inbound messages attached to an existing customer-queue ticket can enter the customer SLA/reopen path. Imported Gmail replies do not invoke the full desk-send SLA hook. Backfill uses ordinary ingestion rather than a separate thread-level final-state pass. Changing a ticket queue does not itself run the full customer assignment/SLA workflow.
6. **Store scope is feature-specific.** Ticket entry points restrict executive visibility, while the policy helper intentionally searches all KB stores. Related-customer ticket summaries in ticket detail do not apply the same executive store filter. These are not strict tenant-isolation guarantees.
7. **Semantic retrieval is an exact distance query in current code.** Chunk vectors have no fixed dimension in the model, and no HNSW/IVFFlat index is defined in the KB migration. This is fine for a small knowledge base and will slow down with a very large one.
8. **Timing and retries are simple.** Gmail calls retry briefly inside the client; beyond that, failures wait for a later loop. A draft that failed is not generated again by itself. Worker restart resets the daily-reconciliation marker and may repeat that day's run.
9. **One mail can become two tickets.** Accounts are independent, so a mail delivered to two connected accounts creates a ticket in each.

These are observations about the present implementation, not changes introduced by this document. Addressing them would require separate code changes and targeted concurrency/recovery tests.
