# Honesty — test build

Honesty is an early-stage dating-app test build. This repository contains a Flask API backed by SQLite and an Expo React Native client.

## Run locally (free)

### 1. Backend
```bash
cd backend
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python app.py
```
The API starts at `http://127.0.0.1:5000`. It creates `honesty.db` and seeds demo users on first run.

### 2. Mobile client
```bash
cd mobile
npm install
npx expo start
```
Set `EXPO_PUBLIC_API_URL` in `mobile/.env` to your computer's LAN IP, e.g. `http://192.168.1.20:5000`, when testing on a physical phone. The phone and computer must be on the same Wi-Fi.

## Demo accounts
The API seeds four profiles: Alex, Maya, Daniel and Noa. Use the account picker in the app; authentication is intentionally demo-only.

## Current scope
- Profile browsing and editing
- Likes and passes
- Mutual likes create matches
- A maximum of five active incoming interests per user (pending likes + active matches; a match is counted once)
- Match-level Prefer / Avoid preference controls
- Match chat
- 48-hour inactivity expiration checked when a match or its messages are accessed
- Block and report endpoints

## Not production-ready
There is no real phone verification, password authentication, push notification, image storage, automated background scheduler, or production-grade moderation. Demo account switching is not secure authentication. SQLite is for local testing only. Do not use real personal or sensitive data.

## API
- `GET /api/health`
- `GET /api/users`
- `GET /api/users/<id>`
- `PATCH /api/users/<id>`
- `GET /api/discover/<user_id>`
- `POST /api/interactions` with `{from_user_id,to_user_id,action}` where action is `like` or `pass`
- `GET /api/incoming/<user_id>`
- `GET /api/matches/<user_id>`
- `GET /api/matches/<match_id>/messages`
- `POST /api/matches/<match_id>/messages`
- `PUT /api/matches/<match_id>/preferences`
- `POST /api/block`
- `POST /api/report`
