# Google Play Data Safety — implementation checklist

**Status: draft, based on the current source code. Do not submit the Play Console form until the open items below are resolved.**

## Data collected by the current app

| Category | Current implementation | Purpose |
|---|---|---|
| Email address | Account email | Account creation, sign-in, verification and password reset |
| Account credentials | Password hash; local authentication token | Authentication and session management |
| Personal information | Display name, self-reported age, gender, city and country | Profile display and matching |
| Optional profile details | Work, religion, diet, interests and conversation preferences | User-created profile and discovery |
| Photos and videos | Up to two profile photos, normalized to JPEG and stripped of EXIF | Profile display |
| Messages | Chat messages between matched users | Messaging |
| App activity | Likes, passes, matches, blocks, reports and match outcomes | Matching, safety and service operation |
| Legacy verification metadata | Older selected method, request status and reviewer note; new requests are disabled | Historical records only |
| Technical data | Request IP used for rate limiting; hosting providers may process request logs | Security and service operation |

## Data shared

- Public profile fields and profile photos are shown to other users through discovery and matching.
- Chat messages are shared with the other participant in the match.
- Reports and verification-request metadata may be available to authorized moderation reviewers.
- Render hosts the backend and database.
- GitHub Pages hosts the public website and static app files.
- Brevo processes account email addresses and transactional email content.
- Google Fonts currently serves font files and may receive technical connection information such as IP address and browser details.

## Data not collected by the current implementation

- No precise GPS location or geolocation API access; users enter city and country manually.
- No contacts/address book or phone number.
- No payment-card or bank information.
- No government ID, passport image or selfie evidence is uploaded by the current verification form.
- No advertising SDK, advertising ID collection, analytics SDK or cross-app tracking was found in the app source.

## Security and deletion

- Network requests use HTTPS.
- Passwords are stored as one-way hashes.
- Profile photos are re-encoded, resized when needed and stripped of EXIF metadata.
- Account deletion removes profile data, photos, messages, matches, likes, blocks, verification requests and email-action tokens.
- Safety reports remain in anonymized form: account identifiers and match association are cleared, but reason, free-text description, status and timestamp remain. The current implementation has no fixed automatic expiry for these anonymized reports.
- Do not claim encryption at rest until the actual Render database configuration and provider documentation have been confirmed. Encryption in transit is implemented.

## Open items before Play Console submission

1. Replace contact placeholders in both public legal pages with a monitored support/privacy email.
2. Add the operator's legal name and confirm the governing-law jurisdiction.
3. Confirm the hosting region, provider log retention and encryption-at-rest details for the Render database.
4. Decide and implement a retention period for anonymized safety reports, or explicitly approve the current indefinite retention.
5. Identity verification is disabled in the current release. Do not advertise or enable badges until secure evidence collection and review are implemented and tested.
6. Review the Google Fonts dependency or self-host the font files if you do not want font requests to disclose technical connection information to Google.
7. Reconcile these notes with the exact answers selected in the Play Console Data Safety form before release.


## External account deletion URL

- Google Play account deletion request URL: https://maor-baranes.github.io/Honesty/delete-account.html
- Users can request deletion without signing in. The server sends a one-time confirmation link to the account email; the hashed token expires after 24 hours and can be used once.
- Confirmation removes the account and associated profile, photos, messages, matches, likes, blocks and verification requests. Safety reports remain in anonymized form as described above.
- The in-app password-confirmed deletion flow remains available.
