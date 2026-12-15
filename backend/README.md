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
- `POST /api/auth/login` — log in
- `GET /api/me` — current account and interest count
- `PUT /api/me/profile` — update profile
- `GET /api/discover` — profiles not yet swiped, excluding full profiles
- `POST /api/interactions` — `{ "target_id": 12, "action": "like" | "pass" }`
- `GET /api/likes/incoming` — pending incoming likes\n- `GET /api/matches` — active matches; expires conversations after 48 hours of inactivity
- `GET /api/matches/:id/messages` — retrieve messages
- `POST /api/matches/:id/messages` — send a message
- `POST /api/matches/:id/end` — unmatch

## Product rules implemented
- Adults only (18+).
- The five-interest limit is counted as active matches plus pending incoming likes. A mutual like is represented by one match, not double-counted.
- Incoming likes are rejected when the recipient is already at the five-interest limit.
- The 48-hour expiry uses server timestamps, not the phone clock.
- Users can only read or write messages in their own matches.

## Next work before real users
- Connect the existing frontend and Android app to these endpoints.
- Add email verification, password reset, rate limiting and abuse controls.
- Add secure photo upload/storage; profile currently accepts URLs only.
- Add push notifications and block/report/moderation workflows.
- Review and test migrations, deployment, backups, logging and secrets.
- Add production security review and end-to-end tests.

A basic API test suite is in `tests/` and runs in GitHub Actions. This is an initial implementation, not production-ready yet. Do not expose it publicly until the remaining security and operational work is complete. The current GitHub Pages app remains a local-only demo.
