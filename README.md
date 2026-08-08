# InsightIQ MVP

A working full-stack slice of the v1 wedge from the product vision doc:
**product/usage analytics** — event ingestion, funnels, and trend charts,
multi-tenant, with a signup/login flow.

## Stack

- **Backend:** FastAPI + SQLAlchemy + SQLite (swap `DATABASE_URL` for Postgres later — no query changes needed)
- **Auth:** JWT session cookie for the dashboard, per-tenant API key for event ingestion
- **Frontend:** server-rendered HTML + vanilla JS + Chart.js (no build step, intentionally — fastest path to a running MVP)

## Setup

```bash
cd insightiq
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

## Run

```bash
cd backend
uvicorn main:app --reload
```

Then open **http://localhost:8000**.

1. Create an account (this creates your tenant + admin user + API key).
2. You'll land on an empty dashboard — click **"Load sample data"** to
   generate ~120 simulated users moving through a signup → purchase funnel,
   spread across the last 30 days.
3. The KPI cards, trend chart, funnel, and top-events list all populate from
   real queries against that data.
4. The API key shown at the bottom of the dashboard is what a real customer
   backend would use to call `POST /api/v1/events` — try it:

```bash
curl -X POST http://localhost:8000/api/v1/events \
  -H "X-API-Key: <your key from the dashboard>" \
  -H "Content-Type: application/json" \
  -d '{"event_name": "signup_completed", "end_user_id": "user_42"}'
```

## What's actually implemented

- Multi-tenant signup/login (JWT cookie sessions)
- **Password reset**: self-service (link generated server-side — see note below) and admin-issued (from Settings → Team)
- Per-tenant API key issued at signup, used to scope all ingested events
- **Rate limiting** on event ingestion: 1000 events/minute per workspace (in-memory — see caveat below)
- Event ingestion: single (`POST /api/v1/events`) and batch (`POST /api/v1/events/batch`)
- **Overview**: summary, volume time series, hardcoded activation funnel, top events, rule-based Insights panel, **getting-started checklist** (shown until you've sent an event, made a funnel, and added a teammate), selectable date range (7/30/90 days), one-click sample data generator
- **Funnels**: create/save/delete custom funnels, **segment by event properties** (e.g. `plan=enterprise`), event-name + property-key autocomplete, live conversion results, CSV export (includes the segment), selectable date range
- **Retention**: Day-1/3/7/14/30 cohort retention curve
- **Users**: searchable directory of end-users, per-user activity timeline (now shows event properties too), CSV export
- **Live**: real-time feed of incoming events (polls every 5s), pause/resume — useful for confirming a new integration is actually sending data
- **Settings**: API key rotation, in-app **Quickstart** guide (curl/JS/Python snippets with your real API key, copy button), team management (add/remove/reset-password, roles: admin/analyst/viewer), **audit log** (admin-only — who rotated the key, changed the team, or created/deleted a funnel, and when)
- **`/healthz`** — unauthenticated health check endpoint (checks DB connectivity too), for uptime/monitoring tools

### About password reset — no email provider is connected

There's no SMTP/email API wired up in this MVP. So:
- **Self-service** ("Forgot password?" on login): generates a real, working reset link — but instead of emailing it, **it's printed to your server's terminal/console**. Watch that window after clicking "Send reset link."
- **Admin-issued** (Settings → Team → "Reset password"): shows the new temporary password once in a browser alert; the admin has to relay it to the teammate directly (Slack, in person, etc.) since there's no email to send it through.

To make self-service reset actually usable for real users, you'd connect an
email provider (e.g. SES, SendGrid, Postmark) and replace the `print()`
calls in `main.py`'s `forgot_password` function with an actual send call.

### About rate limiting — in-memory, single-process only

The 1000 events/minute limit is enforced in a Python dict in the running
process. It resets on restart and does **not** coordinate across multiple
worker processes — if you ever run `uvicorn --workers 4`, each worker
enforces its own separate limit (so the real ceiling becomes 4x higher
than advertised). Fine for one dev server; a production deployment with
multiple workers/instances needs shared state (Redis is the standard
choice) instead.

It's **rule-based, not AI/ML-based** — it compares this week's event volume
and each saved funnel's conversion rates against the prior comparable
period and flags moves bigger than 15%. That's a deliberate choice, not a
placeholder for a "real AI" version: at MVP-stage data volume, a threshold
rule is more predictable and debuggable than a model would be. If you want
actual LLM-generated narrative insights later, that's a separate, larger
piece of work (an API call per computation, a prompt, cost per request) —
worth doing once there's enough usage data to make it valuable.

## Segmentation — how it actually works

Funnels can now be filtered by event properties (e.g. only count events
where `plan=enterprise`). Worth understanding the exact semantics before
trusting the numbers:

**The filter applies to every step's events independently** — not the
"define an entry cohort, then follow those users regardless of what they
do later" approach some analytics tools use. So a funnel segmented by
`plan=enterprise` counts, at each step, only the events that *themselves*
carry `plan=enterprise` in their properties. If a user's `purchased` event
doesn't happen to include that property (even if their `signup_completed`
event did), they won't count at that step.

This was a deliberate simplicity/correctness tradeoff, not an oversight —
happy to build the cohort-based version later if the simpler semantics
turn out to be the wrong fit once you're using this on real data.

Autocomplete for property keys (`/api/v1/events/property-keys`) samples
the 500 most recently received events, not full history — good enough
for suggestions, not a complete list of every key ever sent.

## Bug fixes (this round — no new features)

A full manual audit start to finish. Found and fixed:

- **Attribute-injection risk (real, not theoretical)**: several places embedded user/customer-controlled data (event names, end-user IDs, team member emails) into HTML attributes and inline `onclick` handlers using `escapeHtml()`, which only escapes `&`/`<`/`>` — safe for text content, **not** safe for attributes, since it doesn't escape quote characters. One case (the Live page's event-properties tooltip, which embeds `JSON.stringify()` output — always containing `"` characters) was guaranteed to render broken, not just theoretically exploitable. Added proper `escapeAttr()`/`jsAttr()` helpers in `common.js` and fixed every affected call site (Users timeline, Live tooltip, Funnels autocomplete/delete, Settings team actions). Verified against adversarial inputs (quotes, `<script>` tags, ampersands) with an actual round-trip test, not just code review.
- **Unhandled fetch failures**: `loadAll()` (Overview), `loadFunnels()`, `deleteFunnel()`, and `loadTeam()` all assumed their API calls would succeed. If the backend ever errored, these threw unhandled exceptions that silently broke the page instead of showing an error. All now fail gracefully with a visible message, matching the pattern already used elsewhere (Retention, Users, Live).
- **Privilege-escalation footgun**: the `User.role` database column defaulted to `"admin"`. Every current code path sets the role explicitly, so this wasn't live-exploitable today — but it meant any future code that created a user without specifying a role would silently make them an admin. Changed the default to `"analyst"`.
- **Header-injection hardening**: the funnel CSV export built its filename directly from the funnel's (user-chosen) name. Now sanitized to safe characters only before use in the `Content-Disposition` header.
- **Misleading success message**: the "forgot password" form on login showed a success message even when the request failed validation (e.g. malformed email). Now checks the response status first.

None of this changes anything in "What's explicitly NOT here yet" below — those are scope decisions, not bugs.

## Security review — what's actually been checked

**A focused check, not a professional audit.** For real customer data, get
an actual security review before launch — this is what one person, working
in code, verified:

**Checked and confirmed OK:**
- **Cross-tenant data access**: every endpoint taking a resource ID (funnel, team member, end-user) was checked — all filter by `tenant_id`, not just the resource ID. This is the most important thing to get right in a multi-tenant app, and it's consistently correct.
- **JWT handling**: algorithm is pinned (`algorithms=[ALGORITHM]` on decode), so no "alg: none" downgrade attack.
- **SQL injection**: everything goes through SQLAlchemy's ORM with parameterized queries — no raw string-built SQL anywhere.
- **CORS**: no wildcard CORS configured, so the browser's default same-origin protections are intact (this was never explicitly configured either way — worth a deliberate decision before this is customer-facing).

**Found and fixed this session:**
- **No brute-force protection on login** — `/auth/login` had zero attempt limiting; anyone could script unlimited password guesses against a known email. Now capped at 10 attempts / 15 minutes per email, in-memory (same single-process caveat as the ingestion rate limiter above).
- **No abuse protection on password reset** — `/auth/forgot-password` could be spammed against one email (console spam, DB row spam). Now capped at 5 requests / 15 minutes per email.
- (Plus the attribute-injection, privilege-escalation-footgun, and header-injection fixes above.)

**Explicitly NOT checked — real gaps, not just theoretical:**
- No dependency vulnerability scan. Run `pip-audit` after installing — there's no network access in the environment this was built in to check `fastapi`/`python-jose`/etc. against a live CVE database.
- No session revocation: JWTs are stateless, so a password reset or admin-removal doesn't invalidate an already-issued session token until it expires (up to 24h). A stolen token stays valid for its full remaining lifetime.
- No CSRF token (relying on `SameSite=lax` cookies + no state-changing GET endpoints — real protection, but untested, not defense-in-depth).
- No penetration testing, no fuzzing, no load testing under adversarial conditions.
- Rate limiters throughout are in-memory/single-process — resets on restart, doesn't hold under `--workers > 1` (see the ingestion rate-limiting note above for the full explanation).

## Performance — what was actually a bottleneck, and what I did about it

Checked real query patterns against actual index coverage rather than
guessing. Found and fixed:

- **Users list/export** grouped by `end_user_id` filtered by `tenant_id` with no composite index covering that combination — full scan every call. Added `ix_events_tenant_end_user`.
- **Live view** orders by `received_at` filtered by `tenant_id` — `received_at` had **no index at all**, and this is the highest-frequency query in the app (every open Live tab polls it every 5 seconds). Added `ix_events_tenant_received`.
- **Retention** loaded *every event the tenant has ever sent* into Python memory, unbounded — flagged as a known limit in an earlier round's comment, but never actually fixed until now. Bounded to the last 400 days. **This changes behavior, not just speed**: a user whose first-ever event was more than 400 days ago is now excluded from the cohort entirely. 400 days was chosen deliberately (a full year of margin past the widest reported window, Day 30) — not an arbitrary number. The Retention page now shows this window explicitly so it's not a hidden assumption.

Both new indexes apply automatically to existing databases via the same
lightweight startup-migration mechanism used for the `filters` column
(see below) — you'll see `[InsightIQ] Migrated: added index ...` print
in the console once, the first time you start the server after this update.

**Not done / real remaining gaps:**
- No caching layer — every dashboard load recomputes everything from scratch. Fine at MVP scale; will matter once traffic grows.
- `compute_funnel()` still issues one query per step sequentially rather than a single combined query — fine for typical funnels (a handful of steps), would matter for very long ones.
- No load testing was performed. These are informed fixes from reading query patterns against index coverage, not measurements from an actual profiler or benchmark — the honest caveat that applies to everything in this app that I can't run myself.

## Accessibility — what was checked, what was fixed

**Color contrast**: actually computed WCAG contrast ratios for the palette
(not eyeballed) — muted text, accent, and danger colors all pass AA
comfortably (5.5:1 to 12.8:1 against a 4.5:1 requirement). No changes
needed there. The one thing that doesn't pass — border color against
background, 1.3:1 — is a decorative UI-boundary contrast criterion
(WCAG 1.4.11), lower severity than text contrast and commonly not met even
in polished products. Noted, not chased.

**Fixed real interaction gaps:**
- Icon-only "×" remove buttons (Funnels step/filter builder) relied only on a `title` tooltip, which isn't reliably announced by screen readers. Added proper `aria-label`.
- **Users table rows were mouse-only** — `onclick` on a `<tr>` has no keyboard equivalent, so keyboard and screen-reader users had no way to open a user's timeline at all. Now focusable (`tabindex="0"`), properly labeled, and operable with Enter/Space, with a visible focus ring.
- Two places removed the default focus outline (`outline: none`) without a strong enough replacement — form inputs now get a real focus ring (`box-shadow`), not just a subtle border-color shift.
- The timeline modal had no dialog semantics (`role`, `aria-modal`), no Escape-to-close, and didn't return focus to whatever triggered it — a keyboard user would lose their place in the page after closing it. All three fixed.

I made one mistake building this and want to be upfront about it rather
than bury it: I first wrote the new `aria-label` using the wrong escaping
helper (`jsAttr`, meant for embedding text inside inline JavaScript, not
for plain attribute text) — it would have leaked literal quote characters
into what a screen reader announces. Caught it by re-reading my own diff,
fixed it, and verified the fix with the same adversarial-input test
approach used in the earlier security round, not just a visual check.

## Restart required

Every backend code change (`main.py`, `models.py`, `schemas.py`, etc.)
needs a full server restart — **`Ctrl+C`, then `uvicorn main:app --reload`
again.** A browser refresh alone only picks up frontend changes.

**On database changes:** there's no real migration tool (Alembic) wired up
for this MVP. New *tables* are handled automatically — `create_all()`
creates any table that doesn't exist yet. New *columns on an existing
table* are not — those need a one-off migration, which this app runs
automatically at startup when needed (you'll see a `[InsightIQ] Migrated:
...` line print once in the server console). Current state: `SavedFunnel`
gained a `filters` column this way; `AuditLog` is a brand-new table so it
needed no such step. If you ever see a `no such column` error after
pulling an update, that's the signature of this gap — tell me and I'll
add the migration step for whatever changed.


## What's explicitly NOT here yet (MVP scope cut, not oversights)

- **Tenant isolation is application-layer only** (every query filters by `tenant_id` from the session/API key). A production baseline should harden this with database-level Row Level Security — flagged as a real decision to make, not done here.
- **Role enforcement is partial** — admin-only actions (rotate API key, add/remove team members) are now enforced server-side. Analyst vs. viewer is still not differentiated anywhere (both can currently do the same read actions).
- **No rate limiting** on the ingestion endpoint.
- **No email verification** at signup — anyone can sign up with any email address, nothing confirms they own it.
- **Funnel counting is set-based, not strictly sequential** — it checks "did this user do event N," not "did they do event N *after* event N-1." Fine for a demo, not for a real funnel product.
- **Secrets:** `SESSION_SECRET` has an insecure dev default — must be set via real env var before this touches production data.

## Testing status — please read before assuming this "just works"

I don't have network access in this environment, so I could not `pip install`
and actually run the server end-to-end here. I syntax-checked every file
(`python -m py_compile`) and carefully traced the request/response logic by
hand, including the auth flow, the tenant-scoping boundary, and the funnel
query — but there's no substitute for actually running it. Please run it
locally per the steps above and tell me what breaks; I'd rather fix a real
error you hit than claim this is bulletproof.

## Suggested next step

Once this runs cleanly for you, the natural next slice is either:
(a) retention curves (cohort-based, a common ask right after funnels), or
(b) the AI-insight feature from the product vision doc (e.g. auto-flagging
a funnel-step drop). Let me know which you want next.
