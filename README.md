# Honesty — tester build

Honesty has two ways to run:

- **Live-account mode:** [GitHub Pages](https://maor-baranes.github.io/Honesty/) connects to the configured Flask API for shared accounts, discovery, incoming likes, matches and chat.
- **Local demo mode:** the same site and standalone [Honesty.html](./Honesty.html) can run with local demo profiles and device-local data.

The Android tester APK is built from the same frontend and published in [Releases](https://github.com/Maor-Baranes/Honesty/releases). GitHub Actions also builds an Android App Bundle (AAB) artifact for release preparation.

## Implemented product mechanics

- A five-slot limit shared by incoming likes and active matches. A mutual match occupies one slot; rejecting an incoming like or blocking its sender frees the slot.
- Equal-sized female/male discovery cohorts. Surplus profiles are held outside discovery until the smaller side catches up.
- Must-have traits and mutual red-flag dealbreakers.
- Swipe, Compatibility and Blind Date modes for real accounts. Paid AI and Speed Dating modes remain in the local demo and are not enabled for real accounts.
- Incoming-like inbox with Like back and Reject actions.
- 48-hour inactivity expiry, freeing both users' slots.
- Cross-device chat with automatic message refresh while a conversation is open.
- Blocking, unblocking, reporting, moderation review queue, verification-request queue, password changes and account deletion.
- Rate limits on authentication and safety reports.

## Important limitations

This is a beta, not a production-ready dating service.

- Real identity verification is not automatic. The app records a manual review request; a reviewer still needs a secure way to verify evidence.
- New production accounts require email verification before login; password-reset emails are sent through the Brevo API. Accounts with a verified email status remain usable. Accounts with a missing or pending verification record must use the resend-verification flow before logging in.
- Push notifications and timed live Speed Dating are not implemented.
- Profile photos are not stored in a dedicated secure upload service.
- Average like/pass rates are measured separately for women and men: each user's likes divided by their likes plus passes, then averaged across users of each sex. Views without a decision do not count. Discovery rewards users whose mutually confirmed in-person meetings are at least 20% of their historical matches. Otherwise, the match-volume penalty begins after 20 matches plus five for every pair of confirmed meetings; maintaining the 20% ratio protects users even beyond 50 matches.
- The live API depends on correct Render environment variables and a persistent PostgreSQL database. The frontend's configured API address alone does not prove that the service is healthy or correctly configured.
- Admin review endpoints require a private `ADMIN_REVIEW_TOKEN`. Never place that token in the frontend.

Production startup fails closed on Render if either signing secret is missing or still set to the development fallback, or if the database is not PostgreSQL. This prevents a misconfigured deployment from silently accepting forgeable tokens or using ephemeral SQLite storage.

## Development and checks

- Backend: see [backend/README.md](./backend/README.md).
- Frontend syntax check: `npm run check:frontend`.
- Backend tests run in GitHub Actions.
- GitHub Actions deploys GitHub Pages, builds the Android tester APK, and produces an Android App Bundle artifact.
- Android adaptive and legacy launcher icons plus web/PWA icons are generated consistently from `scripts/generate-app-icons.mjs`.
- The Android release build targets Android 16 (API 36), uses a compatible Android Gradle Plugin, and assigns a monotonically increasing build number in CI. The CI release build signs its AAB only when all four Android upload-key secrets are configured in GitHub Actions. Without them, CI labels and stores the AAB as unsigned. The signing setup never uploads to Google Play.
- To create the permanent Android upload key without a local project copy, first add a strong private `ANDROID_KEY_PACKAGE_PASSWORD` under repository Settings → Secrets and variables → Actions. Then open **Actions**, run **Generate Android upload key**, and download the encrypted `Honesty-Android-Upload-Key-ENCRYPTED` artifact before it expires (1 day). Extract it with 7-Zip (AES-256) using the password you set. Keep the keystore and generated secret values in a secure backup. Add the values in `GITHUB_SECRETS.txt` plus the Base64 contents of `ANDROID_KEYSTORE_BASE64.txt` as the four Actions secrets `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`, and `ANDROID_KEYSTORE_BASE64`. The repository is public, so the workflow encrypts the artifact before upload. This workflow only generates a signing key; it does not publish anything to Google Play.


## Legal and Google Play preparation

- Public policy drafts: [Privacy Policy](https://maor-baranes.github.io/Honesty/privacy.html) and [Terms of Service](https://maor-baranes.github.io/Honesty/terms.html).
- Internal Play Console data-handling checklist: [PLAY_STORE_DATA_SAFETY.md](./PLAY_STORE_DATA_SAFETY.md).
- The public legal pages are drafts until the operator identity and support/privacy email are filled in. The verification form currently records a selected method and request status only; it does not collect identity-document or selfie evidence.


## Safety moderation console

- Private reviewer console: [moderation.html](https://maor-baranes.github.io/Honesty/moderation.html).
- It reviews safety reports and verification-request metadata through protected backend admin endpoints. Report decisions can mark a report reviewed, dismiss it, or suspend the reported account; verification approvals require a reviewer note.
- Before using it, configure a strong `ADMIN_REVIEW_TOKEN` secret in the Render service environment. The console does not contain that secret; it stores a reviewer-entered token only in the current browser tab's session storage and provides a clear-token action.
- The queue APIs are cursor-paginated and return at most 100 records per request. The console loads 50 at a time.
- Verification requests currently contain method/status metadata only. The console cannot inspect identity documents or selfie evidence because the app does not collect them.


## Google Play preparation

- Listing copy and screenshot plan: [PLAY_STORE_LISTING.md](./PLAY_STORE_LISTING.md).
- Decisions intentionally deferred until the owner is available: [RELEASE_DECISIONS.md](./RELEASE_DECISIONS.md).
- External account deletion request page: https://maor-baranes.github.io/Honesty/delete-account.html.
- Private moderation console: https://maor-baranes.github.io/Honesty/moderation.html. It requires the Render `ADMIN_REVIEW_TOKEN` environment secret.
- The Android release workflow builds and verifies a signed AAB. It does not upload to Google Play.
