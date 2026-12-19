# Honesty backend

Flask + SQLAlchemy API for Honesty. SQLite is supported for local development; PostgreSQL is intended for a persistent multi-user deployment.

## Run locally

1. Create a virtual environment.
2. Install dependencies: `pip install -r requirements.txt`.
3. Copy `.env.example` to `.env` and set strong, unique `SECRET_KEY` and `JWT_SECRET_KEY` values.
4. Set `DATABASE_URL` if using PostgreSQL. The app creates missing tables at startup; existing column changes still require a migration.
5. Start with `python run.py`.

Health check: `/api/health` (returns 503 if the database cannot execute a query).

## API

- `POST /api/auth/register`, `POST /api/auth/login` — registration and login (rate-limited; new production accounts must verify email first).
- `POST /api/auth/email/verify`, `POST /api/auth/email/resend` — one-time email verification links.
- `POST /api/auth/password/forgot`, `POST /api/auth/password/reset` — generic forgot-password response and one-time reset links.
- `PUT /api/me/password` — change password after confirming the current password.
- `GET /api/me`, `PUT /api/me/profile` — account and profile.
- `DELETE /api/me` — permanently delete the account and associated app data; requires the current password.
- `GET /api/discover` — balanced discovery cohort, prioritizing profiles with fewer mutually confirmed in-person meetings; includes average like/pass decision rates by sex.
- `POST /api/discover/:id/view` — records an idempotent impression when a discovery card is actually displayed.
- `POST /api/interactions` — like or pass.
- `GET /api/likes/incoming` — incoming likes.
- `POST /api/likes/incoming/:swipe_id/reject` — reject an incoming like and free its slot.
- `POST /api/discover/blind-date` — random eligible blind-date match.
- `GET /api/matches`, `GET /api/matches/:id/messages`, `POST /api/matches/:id/messages`, `POST /api/matches/:id/end` — matches and chat.
- `GET /api/matches/history`, `POST /api/matches/:id/outcome` — past conversations and private outcome tracking (`met` / `did_not_work`). A successful match requires both participants to report `met`.
- `POST /api/users/:id/block`, `DELETE /api/users/:id/block`, `GET /api/blocks` — block and unblock.
- `POST /api/reports` — submit a safety report.
- `POST /api/verification/request` — currently returns 503; identity verification is disabled until secure evidence collection is implemented.
- `GET /api/admin/reports`, `POST /api/admin/reports/:id`, `GET /api/admin/verifications`, `POST /api/admin/verifications/:id` — private review endpoints requiring `X-Admin-Token: ADMIN_REVIEW_TOKEN`.

## Enforced product rules

- Adults only (18+).
- Five occupied slots total: pending incoming likes plus active matches. Mutual matching converts the incoming like to a match without double-counting.
- Rejecting a like, ending a match, blocking someone, or the 48-hour expiry releases the relevant slot.
- A target at five occupied slots cannot receive another like.
- Discovery exposes equal-sized female/male cohorts, selected independently of each viewer's blocks. A profile outside the selected cohort cannot discover anyone until the counts balance.
- Discovery scans eligible profiles in bounded batches, so an early run of incompatible profiles cannot hide compatible profiles beyond the first batch. Within the eligible pool, discovery ranking rewards users whose mutually confirmed in-person meetings are at least 20% of their total historical matches. Below that ratio, the match-volume penalty starts after 20 matches plus five for every pair of confirmed meetings (0 → 20, 1–2 → 25, 3–4 → 30, etc.); only matches beyond that threshold reduce priority. Maintaining the 20% ratio protects users from the volume penalty even above 50 matches.
- Like/pass measurement is based only on decisions: for each user, likes ÷ (likes + passes) × 100. The arithmetic mean of those individual user rates is reported separately for women and men; users with no decisions are excluded. Impressions and profile views do not enter this calculation.
- Both users' age ranges and must-have traits must accept one another; red-flag conflicts are checked in both directions. Both likes and passes are restricted to profiles genuinely eligible for discovery.
- Selected must-have traits are required. Red-flag conflicts are checked in both directions.
- Blocked pairs cannot discover or interact with one another; blocking ends an active match.
- Reports enter a private queue. An administrator actioning a report suspends the account, invalidates its sessions, hides its profile, ends its active matches, and removes its swipes so it cannot occupy other users' slots.
- Identity verification is currently unavailable. The API rejects new requests and the moderation endpoint cannot approve legacy metadata-only requests. No badge is issued without a future secure evidence-collection and review workflow.
- Passwords are hashed; deleted-account tokens are rejected; authentication and reports are rate-limited.
- Match expiry uses server timestamps. Expired matches are swept in batches during API traffic, and are also excluded from slot counts immediately; no paid scheduler is required. The frontend polls for likes, matches and chat updates while open, with optional browser alerts; this is not background push notification delivery.
- Interactions, chat messages, verification requests and administrative review endpoints have route-specific rate limits. Account deletion requires password confirmation.

## Still requires external infrastructure or a product decision

- **Identity verification:** the current queue stores the requested method and status, not identity documents or liveness evidence. Use a secure verification provider or a deliberately designed evidence-handling process before treating the badge as proof.
- **Email delivery:** Brevo API integration is implemented. Set `EMAIL_API` and `BREVO_SENDER` in Render; optionally set `BREVO_SENDER_NAME` and `FRONTEND_URL`. Accounts with a verified email status remain usable. Accounts created before email verification that have no verification record are treated as unverified and must use the resend-verification flow before login; newly registered production accounts must verify before login. Verify sender approval and end-to-end delivery before public testing.
- **Push notifications:** require push-provider integration and device subscriptions.
- **Photo storage:** profiles currently store submitted photo data/URLs; a dedicated private upload/storage service is still needed.
- **Sex-level like/pass ratio balancing:** the two average decision rates are measured and exposed in discovery. Any additional intervention based on the gap between those averages remains a separate product decision; no individual is penalized for their own like/pass ratio.
- **Timed live Speed Dating and AI Swiper/Matchmaker:** these are paid-mode concepts and are intentionally not part of this free-feature pass.
- **Production readiness:** verify Render secrets, PostgreSQL persistence, backups, logs, abuse response and end-to-end behavior before public launch.

The full backend suite runs in GitHub Actions, with an additional PostgreSQL concurrency test for the five-slot row-lock guarantee. Passing tests do not replace deployment verification or a production security review.


## Production operations

- `FRONTEND_DELETE_URL` optionally overrides the public account-deletion confirmation page. Default: `https://maor-baranes.github.io/Honesty/delete-account.html`.
- `ADMIN_REVIEW_TOKEN` enables the private moderation endpoints used by `/moderation.html`. Keep it only in Render's environment settings; never commit it or place it in a URL.
- `CORS_ORIGINS` controls public web origins. The app also allows Capacitor's local origins `https://localhost` (Android) and `capacitor://localhost` (iOS) so the native WebView can reach the API.
- `RATELIMIT_STORAGE_URI` defaults to `memory://`. This is suitable only while the service runs as a single process/instance; configure shared Redis/Valkey storage before horizontal scaling so account/IP limits remain consistent.
- Account deletion can be requested without signing in through the external page. A hashed, single-use email token expires after 24 hours and uses the same cleanup routine as in-app deletion.
