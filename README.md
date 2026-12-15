# Honesty — independent tester build

Honesty is packaged as one standalone app with three ways to test it:

- **GitHub Pages:** https://maor-baranes.github.io/Honesty/
- **Standalone HTML:** open or download [Honesty.html](./Honesty.html). It runs in a browser without installing anything.
- **Android APK:** download the latest `app-debug.apk` from the repository's [Releases](https://github.com/Maor-Baranes/Honesty/releases). Install it on an Android phone. If Android asks, allow installation from that browser/file manager.

All three currently run in independent local-demo mode. Each tester's data stays on their own device/browser using local storage; testers do not yet share accounts or interact with one another. An initial Flask + SQLAlchemy backend is being developed separately in [backend/](./backend/). It is not deployed or connected to the app yet.

## What's in the demo

- Profile creation and editing, photos, profile visibility, and profile preview
- Age and distance search preferences
- Swipe discovery, compatibility ranking, visibility grid, Blind Date, AI Swiper, AI Matchmaker, and Speed Dating demo modes
- Incoming likes, mutual matches, and the five-slot cap: pending incoming likes plus active matches; a mutual match counts once
- Prefer/Avoid conversation preferences
- Match chat, 48-hour silence expiration, unmatch, report, and post-match outcomes
- Demo profiles, test-mode shortcuts, simulated time, and reset controls

## Important demo limitations

This is a self-contained presentation/test build, not a live dating service. Testers do not interact with one another. Phone verification and identity confirmation are simulated; premium/AI/speed-dating modes use local demo logic rather than live AI or real-time matchmaking. No SMS is sent and no report is transmitted to a moderation team.

## Android build

The repository builds an installable debug APK automatically after changes are pushed to `main`/`master` (or when the workflow is run manually). To build on Windows yourself:

1. Install Node.js 22+ and Android Studio (Android SDK).
2. Run `build-apk.bat`.
3. The APK is saved to `output\\Honesty-debug.apk`.

The GitHub Actions workflow also publishes the APK to Releases and deploys the website to GitHub Pages.


## Backend development

The `backend/` directory contains the initial Flask API, SQLAlchemy models, local SQLite setup, PostgreSQL support, and automated tests. See [backend/README.md](./backend/README.md) for setup and API endpoints. GitHub Actions runs the backend tests. A public API host and frontend integration are still required before real users can interact.
