# Honesty backend (first implementation)

This is a self-hostable Flask + SQLAlchemy API. It is separate from the existing static frontend, so the current GitHub Pages demo continues to work unchanged.

## Stack
- Flask API
- SQLAlchemy models
- SQLite for local development
- PostgreSQL for a deployed multi-user instance
- JWT bearer authentication
- Flask-Migrate for schema migrations

## Run locally
1. Create a virtual environment.
2. Install: `pip install -r requirements.txt`
3. Copy `.env.example` to `.env` and replace both secret keys.
4. From this directory run: `flask --app run.py db init` (first run only), then `flask --app run.py db migrate -m "initial schema"`, `flask --app run.py db upgrade`.
5. Start with `python run.py`.

Health check: `http://127.0.0.1:5000/api/health`.

## First API surface
- `POST /api/auth/register` — create account
- `POST /api/auth/login` — log in (rate-limited)
- `PUT /api/me/password` — change password after confirming the current password
- `DELETE /api/me` — permanently delete the account and associated app data
- `GET /api/me` — current account and interest count
- `PUT /api/me/profile` — update profile
- `GET /api/discover` — equal-sized female/male discovery cohort, filters already-seen, blocked, full and dealbreaker-incompatible profiles
- `POST /api/discover/blind-date` — create a random eligible blind-date match
- `POST /api/users/:id/block`, `DELETE /api/users/:id/block`, `GET /api/blocks` — block and unblock
- `POST /api/reports` — submit a safety report
- `POST /api/verification/request` — request manual identity review
- `GET /api/admin/reports`, `GET /api/admin/verifications` — private review queues (requires `ADMIN_REVIEW_TOKEN`)
- `POST /api/interactions` — `{ "target_id": 12, "action": "like" | "pass" }`
- `GET /api/likes/incoming` — pending incoming likes\n- `GET /api/matches` — active matches; expires conversations after 48 hours of inactivity
- `GET /api/matches/:id/messages` — retrieve messages
- `POST /api/matches/:id/messages` — send a message
- `POST /api/matches/:id/end` — unmatch

## Product rules implemented
- Adults only (18+).
- The five-interest limit is counted as active matches plus pending incoming likes. A mutual like is represented by one match, not double-counted.
- Incoming likes are rejected when the recipient is already at the five-interest limit.
- The 48-hour expiry uses server timestamps, not the phone clock; expired matches no longer occupy a slot.
- The visible discovery cohort is numerically balanced between female and male profiles; surplus profiles wait outside discovery until the smaller group catches up.
- Must-have traits are enforced, and red-flag conflicts are mutual dealbreakers.
- Verification is never self-granted; a private reviewer must approve a pending request.
- Chat clients poll for new messages while a conversation is open.
- Users can only read or write messages in their own matches.

## Still requires external infrastructure or product decisions
- Email verification and password reset require a trusted email-delivery flow.
- Live selfie/ID verification requires a secure verification provider or an evidence-handling process; the current queue only records a review request and method, not ID images.
- The soft like/pass-ratio nudge needs a defined rule before it can be implemented without arbitrary thresholds.
- Push notifications require a push provider and device subscription management.
- Add secure photo upload/storage; profile currently accepts URLs only.
- Add push notifications and block/report/moderation workflows.
- Review and test migrations, deployment, backups, logging and secrets.
- Add production security review and end-to-end tests.

A basic API test suite is in `tests/` and runs in GitHub Actions. This is an initial implementation, not production-ready yet. Do not expose it publicly until the remaining security and operational work is complete. The GitHub Pages frontend now connects to the live API when users choose real-account mode; the local demo remains available separately.
