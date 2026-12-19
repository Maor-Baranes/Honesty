# Honesty — Product, Engineering & Business Handoff

**Last verified against the repository:** 19 December 2026  
**Purpose of this document:** a complete working handoff for a new AI coding agent, developer, product strategist, or business analyst. It describes what Honesty is, what currently works, which parts are prototypes, how the system is built, what is deployed, and what remains undecided. Read this before proposing changes.

> **Important project rule:** Do not silently change the Discovery eligibility, ranking, ordering, or cohort rules. The owner has explicitly distinguished profile loading/performance work from the algorithm that decides who appears and in what order. Any proposed change to those rules must be presented as a product decision and approved first.

---

## 1. Executive summary

Honesty is an adult dating application built around deliberate compatibility and constrained access to incoming attention. Its central mechanics are:

1. Profiles describe more than appearance: intentions, personal traits, dealbreakers, interests, conversation preferences, and self-described strengths/flaws.
2. Discovery is reciprocal: age preferences and must-have/red-flag criteria are checked in both directions.
3. Incoming attention is deliberately limited: pending incoming likes and active matches share a five-slot cap.
4. Discovery uses an equal-sized female/male cohort rather than exposing every registered profile immediately.
5. The system records whether a match actually became an in-person meeting. A meeting counts as successful only when both people independently confirm it.
6. Users can like/pass, match, message, end/block/report, and report post-conversation outcomes.

The product has a working web frontend, a Flask API, a PostgreSQL-backed live-account mode, a local demo mode, and an Android Capacitor build pipeline. It is a **beta / tester build**, not a fully launched or commercially validated dating business.

**The business model is not decided.** There is no live subscription, payment processing, paid entitlement system, ad system, or validated monetization strategy. AI Swiper, AI Matchmaker, and Speed Dating exist as demo-mode concepts/UI only; they are not working paid services for real accounts. This is an important product/business question, not a missing technical toggle.

### Current public surfaces

- Web app: https://maor-baranes.github.io/Honesty/
- Backend API: https://honesty-v6fj.onrender.com/api
- Android tester APK: GitHub Releases, tag `tester-build`
- Standalone local demo: [Honesty.html](./Honesty.html)
- Moderator console: [moderation.html](./moderation.html)
- Account deletion request page: [delete-account.html](./delete-account.html)
- Privacy draft: [privacy.html](./privacy.html)
- Terms draft: [terms.html](./terms.html)

---

## 2. Product definition and intended experience

### 2.1 Product proposition

Honesty is intended to make dating less dependent on superficial volume and more dependent on explicit compatibility, mutual standards, and meaningful outcomes. It tries to address several familiar dating-app dynamics through product mechanics rather than relying only on profile prompts:

- A person should not be able to accumulate unlimited incoming likes and matches.
- Both people's requirements matter; a user should not be shown someone who would reject them based on the same declared hard criteria.
- Profiles outside the currently balanced pool are not automatically exposed.
- Match success should be measured by mutually confirmed in-person meetings, not merely by swipes or matches.
- Users can record whether a conversation led to a meeting and whether it worked out.

This is the current product direction expressed by the implementation. It is **not evidence** that users want these rules, that the rules improve dating outcomes, or that the market will pay for them. Those are hypotheses to validate.

### 2.2 Who it is for / launch scope currently encoded

The current live backend is built around:
- Adults aged 18 and over.
- Two profile-sex values: `f` and `m`.
- Opposite-sex matching only.
- Manually entered city and country.
- A profile that becomes active after name, age and sex are provided.

This is a real current technical/product constraint, not a claim that it is the ideal or final inclusion policy. The owner still needs to decide whether this is the intended launch scope. Do not broaden or narrow it without agreement.

### 2.3 Main app navigation

The authenticated app has four primary tabs:

- **Discover** — swipe/compatibility/blind-date modes.
- **Visibility** — a scrollable grid of the currently loaded visible candidate profiles.
- **Matches** — incoming likes, active conversations, and past conversations/outcomes.
- **Profile** — activity, visibility toggle, profile editor, search preferences, blocked profiles, notifications, password change and account deletion.

Important implementation nuance: in live-account mode, the Visibility tab is populated from the same profiles fetched by `GET /api/discover`. It is **not** a separate endpoint that retrieves the entire userbase. The current UI label should not be interpreted as a global directory.

---

## 3. Runtime modes — do not confuse them

There are two materially different product environments.

### 3.1 Live-account mode

The deployed GitHub Pages frontend connects to the Flask API at the Render URL above. It uses shared server-side accounts and PostgreSQL data.

Real-account authentication is email + password:
- Registration requires a valid email and a password 10–256 characters long (frontend asks for at least 10).
- New accounts must verify their email before they can log in.
- Login, email verification, password reset, password change and deletion are server-backed.
- The JWT is stored in browser/app local storage.
- The account profile, discovery candidates, incoming likes, matches, messages, blocks and history are fetched from the API.
- The app polls for updates while open.

Do not confuse the old phone/SMS-like onboarding screens visible in parts of the original demo interface with the real-account login. Live-account mode presents the email/password flow.

### 3.2 Local demo mode

The standalone [Honesty.html](./Honesty.html) and the demo/testing path in the main frontend use generated sample profiles and device-local state. This is useful for exploring the UI and prototype mechanics without real users.

Demo-mode data is not shared with live accounts or other devices. Resetting demo data does not delete a server account. Test-mode auto-fill, generated avatars, simulated likes/matches, time-advance controls, and simulated behavior are not production services.

The demo contains additional concepts that are not available to real accounts:
- AI Swiper.
- AI Matchmaker.
- Speed Dating.
- Simulated profile and matching behavior.

These are product prototypes, not integrated AI models, live events, or paid services.

---

## 4. Features and mechanics — current implementation

Status labels used below:
- **Live:** implemented in the real-account frontend and backend.
- **Demo only:** visible/usable in local prototype mode, not a real-account service.
- **Disabled / not implemented:** explicitly unavailable or missing.

### 4.1 Account creation and authentication — Live

- Email/password registration and login.
- Passwords are stored as one-way password hashes.
- New production accounts require email verification before login.
- Verification and password-reset links are single-use, hashed server-side, and expire (verification: 24 hours; password reset: 1 hour).
- Resend verification email.
- Forgot/reset password with a generic response that does not disclose whether an account exists.
- Change password after confirming the current password; the server issues a replacement access token.
- Authentication endpoints have rate limits.
- A temporary passwordless email-only test endpoint exists in the code but is disabled on Render and must remain unavailable in production.

Email delivery uses the Brevo transactional email API. Render needs `EMAIL_API` and `BREVO_SENDER`; optional settings include `BREVO_SENDER_NAME` and `FRONTEND_URL`. End-to-end delivery with a real mailbox/provider must be tested before public launch.

### 4.2 Profile creation and editing — Live

The profile includes:
- Display name.
- Self-reported age (18–99).
- Sex category (`f` / `m`).
- City and country, entered manually.
- Biography.
- Up to two profile photos.
- Work/current role, dream job and passion.
- Relationship intention/reason.
- Religion and diet.
- Preferred timing for asking/meeting.
- Conversation preferences (including sexual topics, sarcasm and serious conversation, each marked Prefer/Avoid).
- Topics the user likes discussing and topics they want to know about.
- Self-described positive/green traits, red flags, personal traits and flaws.
- Private discovery preferences, including minimum/maximum age, maximum-distance setting, discovery mode and must-have traits.
- A visibility toggle.

Profile constraints:
- Age must be at least 18.
- Name, age and sex become immutable after profile activation in the current backend.
- Sex must be one of the two supported values.
- Up to two photos are accepted; images are validated, normalized to JPEG, resized as needed and stripped of EXIF metadata.
- Bios reject social-media handles/links and a set of hateful-content patterns.
- Public profile serialization uses an allowlist of fields. Private discovery preferences are returned only on the owner's own profile.
- Client-supplied identity/verification flags are not trusted as server-owned fields.

### 4.3 Discovery eligibility — Live

A candidate must pass the server's eligibility checks before being returned:

1. Both profiles are visible.
2. The viewer and candidate belong to the current balanced discovery cohort.
3. They are in the supported opposite-sex categories.
4. Both people's age preferences accept the other person's age.
5. Each person's must-have traits are satisfied by the other's self-described traits.
6. Red-flag conflicts are checked in both directions.
7. Neither person has blocked the other.
8. The viewer has not already swiped on that candidate.
9. The candidate has fewer than five occupied incoming-interest slots.

The backend scans eligible records in bounded batches so that a large early set of incompatible profiles does not hide compatible profiles further down the database.

**Distance limitation:** the profile/preferences UI contains a maximum-distance setting, but live mode does not currently have GPS/geocoding-based distance filtering. City/country are manually entered. The backend validates/stores the distance setting but does not calculate geographic distance. Do not claim location-aware discovery is operational.

### 4.4 Balanced cohort — Live

The current cohort rule:
- Visible profiles are divided into the two supported categories, female (`f`) and male (`m`).
- The same number from each side is made discoverable.
- The cohort uses the oldest complete visible profiles, with user ID as a deterministic tie-breaker.
- Surplus profiles remain registered but outside the discoverable cohort until the smaller side catches up.
- A profile outside the cohort cannot discover candidates until included in a balanced cohort.

This rule can materially affect liquidity and the perceived usefulness of a new dating app, especially during launch in a small city or a niche market. It is therefore both a product rule and a business/market-liquidity question. It is not merely a backend implementation detail.

### 4.5 Discovery ordering and Compatibility — Live, with two layers

There are two separate ordering concepts. Keep them distinct.

**Server-side discovery priority:**
- Profiles whose mutually confirmed in-person meetings are at least 20% of their historical matches receive a priority/protection treatment.
- Among profiles meeting that ratio, a higher successful-meeting ratio is prioritized.
- For users below the 20% threshold, a match-volume penalty starts after 20 historical matches plus five additional matches for every pair of mutually confirmed meetings: 0 confirmed meetings → 20 matches; 1–2 → 25; 3–4 → 30; etc.
- Beyond the threshold, excess match volume reduces priority.
- Remaining tie-breakers include successful meeting count, total match count and profile user ID.

A meeting is successful for this calculation only when **both participants independently report `met`** for the same match. One-sided or conflicting reports do not count.

**Client-side Compatibility mode:**
- Compatibility mode reorders the candidate profiles already returned by the API using a score calculated in the frontend.
- Current score components include matching relationship intention, religion, diet and meeting timing; shared conversation topics; positive traits that match the other person's self-described traits; red-flag/flaw conflicts; and incompatible conversation preferences.
- The score is a heuristic, not a learned model, psychometric assessment or validated prediction of relationship success.
- In live mode, the backend still determines the eligible candidate pool; Compatibility mode changes the order of that already-fetched pool on the client.

**Owner constraint:** performance optimizations to profile loading must not silently alter either the server-side priority or client-side Compatibility order. Ask before changing eligibility, ranking or order.

### 4.6 Swipe and incoming likes — Live

- One-card-at-a-time swipe/discovery interface.
- Like and pass actions.
- A user cannot repeatedly swipe the same direction on the same pair; the database enforces a unique directed swipe pair.
- Incoming likes appear in the Matches tab.
- The recipient can Like back to create a mutual match, or Reject the incoming like.
- A successful mutual like converts the pending incoming like into an active match; it does not occupy two slots.
- Likes are subject to the five-slot cap described below.

### 4.7 Five-slot attention cap — Live

Each user has a maximum of **five occupied incoming-interest slots**, shared between:
- Pending incoming likes.
- Active matches.

Rules:
- A pending incoming like consumes one slot.
- A mutual match replaces that pending-like slot; it is not counted twice.
- A new like cannot be delivered when the target already has five occupied slots.
- Rejecting a pending like frees a slot.
- Ending a match, blocking the other participant, or match expiry frees the relevant slot.
- Slot calculations exclude stale/expired matches and account for reciprocal likes and existing matches.
- The backend uses row locks/transactional safeguards for concurrent slot changes; a PostgreSQL concurrency test protects this behavior.

This is a core product mechanic. Do not casually change the cap or its counting semantics.

### 4.8 Match expiry — Live

- An active match expires after 48 hours without a new message.
- The clock is based on the server-side `last_message_at` timestamp.
- Expired matches are swept in batches during API traffic and are excluded from slot counts immediately.
- No dedicated paid scheduler is required for the current expiry mechanism.
- Expiry frees both participants' slots.
- The local demo has time-advance controls to test this behavior.

### 4.9 Messaging — Live

- Cross-device messages are stored on the backend.
- Only participants in the relevant match can read or send its messages.
- Messages are limited to 2,000 characters.
- Message history is paginated; the frontend can load older messages.
- While a conversation is open, the frontend polls for new messages.
- The app polls for matches/incoming likes/history approximately every 20 seconds while open.
- Optional browser notifications can alert users while the app is open and browser permission is granted.

**Not implemented:** native/background push notifications. A browser notification permission prompt is not equivalent to a push-notification service.

### 4.10 Blind Date — Live, limited

- A real-account user can request a random eligible blind-date match.
- The concept is to match without showing photos first and let users talk before discovering each other's profiles.
- The backend applies eligibility and slot constraints.
- This is not a timed event, does not require payment, and is not the same as Speed Dating.

### 4.11 Visibility grid — Live UI, limited data scope

- The Visibility tab presents a scrollable grid of currently loaded candidates whose profiles are visible.
- A user can Like from the grid.
- The user can toggle whether their own profile is visible.
- In live mode, this is not a separate global-userbase endpoint; it uses the profiles returned by Discovery. Its scope is therefore limited by cohort membership, eligibility, prior swipes and the current API result.

### 4.12 Match outcomes and meeting success — Live

After a conversation ends, a user can record:
- `met`
- `did_not_work`

The app's past-conversations view distinguishes:
- Only you reported meeting.
- Both users independently confirmed meeting.
- Meeting not mutually confirmed.
- Conversation ended without a confirmed meeting.

Only two independent `met` reports for the same match count as a successful in-person meeting for Discovery priority. These reports are private activity data, not a public rating of the other person.

### 4.13 Blocking and reporting — Live

- Block a user from a profile or conversation.
- Blocked pairs cannot discover or interact with one another.
- Blocking an active match ends it.
- Users can unblock from the Profile tab.
- Safety reports include a reason and optional free-text description.
- Reports are rate-limited and enter a private moderation queue.
- A moderation reviewer can mark a report reviewed, dismiss it, or suspend the reported account.
- Suspension hides the profile, invalidates sessions, ends active matches and removes swipes so the suspended user no longer occupies others' slots.

### 4.14 Identity verification — Disabled

- The profile UI explains that verification is unavailable.
- The current API returns HTTP 503 for new verification requests.
- Historical/legacy records may contain a selected method, status and reviewer note only.
- The app does not collect identity documents, passport images, selfie evidence or liveness evidence.
- No identity badge should be treated as proof, and no verification should be advertised as active.
- The moderation console cannot inspect identity evidence because none is collected.

Re-enabling verification requires a real secure evidence-capture/provider workflow, reviewer process, data-retention design and testing. A method-selection field or manual status alone is not identity verification.

### 4.15 Account deletion — Live

Two paths exist:
- In-app deletion after confirming the current password.
- External deletion request page for users who cannot sign in. The user enters an email and receives a one-time confirmation link if an eligible account exists.

The external deletion token is hashed, single-use and expires after 24 hours. Deletion removes account/profile data, photos, messages, matches, likes, blocks, verification requests and email-action tokens. Safety reports remain in anonymized form (reason, free-text description, status and timestamp); there is currently no automatic expiry for these anonymized records. This retention policy needs an owner decision.

### 4.16 AI and premium concepts — Demo only

The local prototype includes:
- **AI Swiper:** user teaches preferences; conceptually the AI likes or passes profiles.
- **AI Matchmaker:** conceptually connects people with overlapping relationship intentions.
- **Speed Dating:** conceptually runs fast three-minute conversation rounds.

For live accounts these modes are hidden/disabled. There is no connected model inference, live matching service, event scheduling/room infrastructure, entitlement enforcement, subscription, payment provider or purchase flow for them. Treat these as unvalidated product concepts.

---

## 5. Business model and commercial status

### 5.1 What is decided

At present:
- No monetization model has been approved.
- No subscription or payment infrastructure exists.
- No paid feature is actually available to real users.
- The labels “Premium” and the premium-mode UI in the demo do not mean a commercial offering is live.
- No user research, pricing validation, conversion data, retention cohort data, CAC, LTV or unit-economics evidence is documented as established.
- There is no validated evidence yet that the current mechanics create enough differentiated value or liquidity to support a particular price.

Do not describe Honesty as a subscription business, freemium business, paid matchmaking service, or ad-supported service unless that model is subsequently selected and implemented.

### 5.2 Business questions that must be answered

The model cannot be selected just by asking which feature could be put behind a paywall. The relevant questions include:

1. **Customer and market:** Which specific group has the strongest unmet dating need that Honesty can solve? In which initial geography or community can enough compatible users be acquired at the same time?
2. **Problem severity:** Which existing dating-app frustration is sufficiently painful that users will change behavior or pay to solve it?
3. **Differentiation:** Are the five-slot cap, balanced cohort, mutual dealbreakers, compatibility profile and meeting-outcome loop meaningfully different from alternatives—and do users value those differences?
4. **Liquidity:** Can Honesty reliably create enough eligible candidates for each user? What happens when one side, age band, location or preference segment is sparse?
5. **Network effects:** Does each additional user improve the experience for existing users, and how quickly? Does the balanced-cohort rule help trust/fairness or create frustrating exclusion and slow onboarding?
6. **Value capture:** Who receives value, who would pay, what would they pay for, and would charging damage the liquidity or trust needed for the service to work?
7. **Costs:** What variable costs would paid features introduce (AI inference, verification vendor, payment fees, moderation, support, messaging/push, storage, hosting)?
8. **Trust and safety:** Would monetization create incentives that undermine user welfare—for example, paying to bypass the attention cap, buy visibility, or increase the number of incoming likes?
9. **Retention:** What recurring value would justify recurring payment after the initial profile setup and first matches?
10. **Unit economics:** What acquisition cost, paying conversion, revenue per payer, gross margin, churn and support/moderation cost are plausible?

### 5.3 Hypotheses, not decisions

Possible commercial structures can be evaluated later, but none is endorsed by this README:
- Free core product with optional paid features.
- Subscription for recurring utility.
- One-off payment for a specific service or event.
- Paid AI assistance, if it demonstrably produces value and its variable cost is covered.
- Other models discovered through competitor and customer research.

Advertising, paid visibility, paying to bypass fairness/safety limits, and any other model should be assessed against the product's trust proposition rather than assumed to be appropriate.

### 5.4 Recommended investigation sequence

This is a research plan, not a preselected business model:

1. **Product truth audit:** agree which current mechanics are essential to the proposition and which are optional experiments.
2. **Segment the market:** define a small number of concrete user segments and an initial launch geography/community. Avoid treating “everyone who dates” as one customer.
3. **Competitive teardown:** compare direct dating apps and adjacent services on audience, acquisition, onboarding, matching, liquidity, safety, pricing, paywalls and retention. Distinguish what competitors claim from what users actually experience.
4. **Problem interviews:** interview people in the target segment about their most recent real dating-app experiences. Ask for concrete behavior and trade-offs, not whether they “like the idea” of Honesty.
5. **Demand and willingness-to-pay tests:** test specific value propositions and prices with realistic landing pages, concept tests or manual concierge offers. Measure actions such as signup intent, deposits/preorders where legally appropriate, or repeated use—not compliments.
6. **Liquidity model:** model the number of active users needed by geography, age/preferences and sex category to produce an acceptable candidate pool under the actual eligibility rules. Stress-test the equal-cohort rule.
7. **MVP experiment:** run a deliberately small pilot with a measurable hypothesis, a defined cohort, instrumentation and stop/go criteria. Do not build payment infrastructure before validating the paid value.
8. **Unit economics:** estimate acquisition, moderation, support, hosting, payment and any AI/verification variable costs. Calculate break-even scenarios with conservative assumptions.
9. **Choose the model:** compare evidence, strategic fit, operational complexity and incentive effects. Record the decision, assumptions, rejected alternatives and conditions that would change it.

A useful principle for the next product/business discussion: separate **whether people want the product**, **whether the product can reach sufficient local liquidity**, and **whether a particular revenue model can capture value without damaging the product**. They are three different questions.

---

## 6. Architecture and repository map

### 6.1 Stack

- **Frontend:** single-page application in vanilla HTML/CSS/JavaScript, primarily [index.html](./index.html).
- **Standalone demo:** [Honesty.html](./Honesty.html).
- **Backend:** Python 3.12, Flask, Flask-JWT-Extended, Flask-Limiter and SQLAlchemy.
- **Database:** PostgreSQL in production; SQLite supported for local development/tests.
- **Hosting:** GitHub Pages for the web frontend; Render for the Flask API; Neon PostgreSQL for persistent database storage.
- **Email:** Brevo transactional email API.
- **Android:** Capacitor 7.6.11, Android Gradle build, Android API 36 target in CI.
- **Security scanning:** GitHub CodeQL, pip-audit, npm audit and Android compatibility/privacy checks.

### 6.2 Important files

| Path | Purpose |
|---|---|
| `index.html` | Main frontend, UI, local demo behavior and real-account API client |
| `Honesty.html` | Standalone local/demo prototype |
| `backend/app/__init__.py` | Flask app factory, configuration, extensions, database setup and production safeguards |
| `backend/app/models.py` | SQLAlchemy database models |
| `backend/app/routes.py` | API endpoints, authorization, matching/discovery rules and serialization |
| `backend/tests/test_api.py` | Backend API, product-rule, security and regression tests |
| `backend/README.md` | Backend setup, endpoint summary and operational notes |
| `moderation.html` | Private reviewer interface |
| `delete-account.html` | Public external account deletion request flow |
| `privacy.html` / `terms.html` | Public legal drafts |
| `PLAY_STORE_LISTING.md` | Store listing draft and screenshot checklist |
| `PLAY_STORE_DATA_SAFETY.md` | Data Safety implementation checklist |
| `RELEASE_DECISIONS.md` | Owner decisions and outstanding release items |
| `.github/workflows/backend-tests.yml` | Backend tests, PostgreSQL concurrency test and Python dependency audit |
| `.github/workflows/codeql.yml` | CodeQL analysis |
| `.github/workflows/build-and-publish.yml` | GitHub Pages deployment and Android tester/release builds |
| `scripts/` | Web preparation, icon generation, Android release and compatibility checks |
| `tests/frontend-auth.mjs` | Browser test for real-account authentication UI |

### 6.3 Data model

Main SQLAlchemy tables:
- `users`: email, password hash, creation time.
- `profiles`: display fields, photos, preferences, details JSON, visibility and update time.
- `swipes`: directed like/pass decisions; unique constraint per from-user/to-user pair.
- `profile_impressions`: unique viewer/profile pair impressions.
- `profile_impression_backfill`: marker for impression backfill.
- `matches`: normalized user pair, creation time, last-message time, ended timestamp/reason.
- `messages`: match, sender, body, timestamp.
- `blocks`: blocker/blocked pair.
- `reports`: reporter/reported account references, optional match, reason, description, status, timestamp.
- `match_outcomes`: per-user `met` / `did_not_work` report for a match.
- `verification_requests`: legacy method/status/reviewer note metadata only.
- `email_verifications`: account email verification state.
- `email_action_tokens`: hashed, expiring, single-use verification/reset/deletion tokens.

The profile's `details` and `preferences` are JSON fields. Treat the backend allowlists and validation in `routes.py` as authoritative; do not assume every key a demo profile happens to contain is persisted or supported by the live API.

---

## 7. API surface

All paths below are relative to `/api`. Authenticated routes use a bearer JWT unless otherwise stated.

### Authentication and account
- `POST /auth/register`
- `POST /auth/login`
- `POST /auth/email/verify`
- `POST /auth/email/resend`
- `POST /auth/password/forgot`
- `POST /auth/password/reset`
- `POST /auth/account-deletion/request`
- `POST /auth/account-deletion/confirm`
- `PUT /me/password`
- `GET /me`
- `PUT /me/profile`
- `DELETE /me`
- `GET /health`

### Discovery and interaction
- `GET /discover`
- `POST /discover/:target_id/view`
- `POST /interactions`
- `POST /discover/blind-date`
- `GET /likes/incoming`
- `POST /likes/incoming/:swipe_id/reject`

### Matches and messages
- `GET /matches`
- `GET /matches/history`
- `POST /matches/:match_id/outcome`
- `GET /matches/:match_id/messages`
- `POST /matches/:match_id/messages`
- `POST /matches/:match_id/end`

### Safety and moderation
- `POST /users/:target_id/block`
- `DELETE /users/:target_id/block`
- `GET /blocks`
- `POST /reports`
- `POST /verification/request` — currently disabled; returns 503.
- `GET /admin/reports`
- `POST /admin/reports/:report_id`
- `GET /admin/verifications`
- `POST /admin/verifications/:request_id`

Admin endpoints require the private `X-Admin-Token` header matching the Render `ADMIN_REVIEW_TOKEN`. Never expose this token to the frontend bundle, Git, a URL, or a public issue.

For exact request/response contracts, validation and authorization behavior, read the endpoint implementation in `backend/app/routes.py`; this README is a product/architecture map, not a substitute for API schema tests.

---

## 8. Deployment and operations

### 8.1 Current deployment facts

Last checked 19 December 2026:
- Git branch: `main`.
- Latest verified application commit: `926ee3ae588c674fac9a8193d8d0def317263baf`.
- Render service: `srv-dchf8j1ksfps73a09h6g`.
- Render URL: `https://honesty-v6fj.onrender.com`.
- Render plan: Free, Ohio region, one instance.
- Database: external Neon PostgreSQL. Its exact project region, plan, history window and backup configuration have not been independently verified.
- The latest checked Render deployment was live; Gunicorn started and the service returned HTTP 200 for the root route.
- The API exposes `GET /api/health`, which performs a database query and returns 503 if the database is unavailable. Render's configured HTTP health-check path is currently blank, so Render is not yet configured to call this endpoint.
- `ADMIN_REVIEW_TOKEN` was not configured in Render at the last check; the moderation console's protected queues therefore require this setup before use.

These are time-stamped observations, not guarantees that infrastructure settings have not changed since.

### 8.2 Required production environment

Relevant settings include:
- `SECRET_KEY` — strong unique Flask signing secret.
- `JWT_SECRET_KEY` — strong unique JWT signing secret.
- `DATABASE_URL` — PostgreSQL connection string in production.
- `EMAIL_API` — Brevo API key.
- `BREVO_SENDER` — approved sender email.
- `BREVO_SENDER_NAME` — optional sender display name.
- `FRONTEND_URL` — optional frontend base URL used in email links.
- `FRONTEND_DELETE_URL` — optional external deletion page URL.
- `CORS_ORIGINS` — allowed web origins.
- `ADMIN_REVIEW_TOKEN` — private moderation token.
- `RATELIMIT_STORAGE_URI` — defaults to in-memory storage.

Production startup is designed to fail closed if signing secrets are missing or left at development fallback values, or if the production database is not PostgreSQL.

### 8.3 Operational caveats

- Render is currently a single free instance. Cold starts, resource limits and availability characteristics should be expected.
- Rate limiting currently defaults to in-memory storage. This is suitable only for the present single-instance setup; use shared Redis/Valkey before horizontal scaling.
- Confirm Neon region, plan, history window and backup/restore procedure in the Neon console.
- Configure Render's HTTP health check to `/api/health`.
- Verify Brevo sender approval and real delivery.
- Establish a real moderation owner, response-time policy and escalation path.
- Test backup restoration, not just backup existence.
- Do not assume a passing CI run proves production email, Android behavior, database recovery or moderation operations.

---

## 9. Privacy, safety and legal state

### Data currently handled

The app processes:
- Email and password hash.
- Display name, self-reported age, sex category, city/country, bio and profile photos.
- Optional profile details such as work, religion, diet, interests, conversation preferences and traits.
- Private search preferences and must-have criteria.
- Likes, passes, matches, messages, blocks, reports and match outcomes.
- Legacy verification metadata.
- Request IP for rate limiting; hosting providers may process connection logs.

No precise GPS location, contacts/address book, phone number, payment-card data, government ID or selfie evidence is collected by the current app implementation. There is no advertising SDK, advertising ID collection, analytics SDK or cross-app tracking found in the current source.

### Data visibility and handling

- Profile fields/photos are shown to other users through discovery.
- Private search preferences are returned only to the profile owner.
- Messages are shared with the match participant.
- Reports and legacy verification metadata are available to authorized moderators.
- Profile photos are stored in the application database, not a dedicated private media service.
- Photos are re-encoded/resized and EXIF metadata is stripped.
- Account deletion removes most account-associated data; anonymized safety-report content remains without an automatic expiry.
- Do not claim encryption at rest for this specific database project until the actual Neon project configuration and connection settings have been checked. Neon documents platform-level encryption and TLS, but that is not proof of this project's exact configuration.

### Legal publication blockers

The Privacy Policy and Terms are drafts. Before public release:
- Add the operator's legal name.
- Add a monitored privacy/support email.
- Decide the governing-law jurisdiction.
- Review data retention, especially anonymized reports.
- Confirm hosting region/provider log retention and project-specific encryption/backup details.
- Have the final documents reviewed for the actual operating jurisdiction and product.

See [PLAY_STORE_DATA_SAFETY.md](./PLAY_STORE_DATA_SAFETY.md) and [RELEASE_DECISIONS.md](./RELEASE_DECISIONS.md).

---

## 10. Testing and release status

### Current automated checks

The latest recorded verification in the repository:
- 73 backend tests passed; 1 skipped.
- PostgreSQL row-lock/concurrency test passed.
- CodeQL passed for Python and JavaScript.
- Python dependency audit passed.
- npm audit and Android compatibility/privacy checks passed.
- Android APK and signed AAB artifacts were produced in CI.
- The AAB signing workflow verifies the signature when the four Android signing secrets are configured.

Recent Discovery performance work:
- Balanced-cohort selection loads only the fields required to identify cohort membership, rather than full profile objects.
- Incoming-interest slot counts are loaded in two grouped queries rather than N+1 per-profile queries; a regression test asserts the query count.
- Like/pass metrics use a compact aggregate query rather than loading full profile records; a regression test checks query count and rate equivalence.
- These optimizations were intended to preserve candidate eligibility and order.

### Android / Google Play

- Capacitor app ID: `com.maorbaranes.honesty`.
- Android build targets API 36 in CI.
- CI creates an APK tester artifact and an AAB release artifact.
- The AAB can be signed and signature-verified using repository Actions secrets.
- The workflow does **not** upload to Google Play.
- No Play Store submission has been made.
- Physical-device QA, genuine screenshots, content rating, final Data Safety form and reviewer access remain outstanding.

---

## 11. Known limitations and unresolved decisions

### Product and market
- The business model and pricing are not selected or validated.
- Initial target segment, launch geography and acquisition channel are not decided in this document.
- Validate whether the two-category opposite-sex launch scope is intentional.
- Validate the equal-cohort rule against real launch liquidity.
- Validate the five-slot cap and 48-hour expiry with actual users.
- Decide whether the current product proposition has a sufficiently strong differentiator.

### Feature and experience
- No GPS/distance calculation despite a distance preference field.
- Visibility is not a global directory in live mode.
- No background push notifications.
- No live AI Swiper/AI Matchmaker.
- No timed live Speed Dating.
- No payment/subscription/entitlement implementation.
- No secure identity verification.
- No dedicated private photo storage/CDN service.
- The live Discovery response may include up to 300 profiles with their photo data, which can make payloads large; lazy photo delivery or a media service has not been implemented.

### Operations, compliance and release
- Render HTTP health check is not configured to use `/api/health`.
- `ADMIN_REVIEW_TOKEN` is not configured at last inspection.
- Real Brevo delivery flow needs end-to-end testing.
- Neon region/plan/history/backup configuration needs verification.
- Backup restore needs an operational test.
- Moderation ownership, staffing, escalation and response time need to be defined.
- Anonymized safety-report retention has no automatic expiry; choose a retention policy.
- Legal operator/contact/jurisdiction placeholders need completion.
- Android physical-device QA and Play Store submission are outstanding.

The authoritative owner decision list is [RELEASE_DECISIONS.md](./RELEASE_DECISIONS.md). Update that file when a decision is actually made; do not convert an open question into a decision by implication.

---

## 12. Instructions for the next AI agent

1. Read this document first, then inspect only the relevant source sections needed to implement a requested task.
2. Treat `backend/app/routes.py` as the authority for server-side rules, `backend/app/models.py` for persistence, and `index.html` for the real-account frontend/API client and local demo behavior.
3. Keep live-account behavior separate from demo-only behavior. A demo button or screen is not evidence of a production backend feature.
4. Do not claim a feature is live unless both its frontend path and backend/service behavior exist.
5. Do not change Discovery eligibility, cohort membership, server priority, client Compatibility scoring, or candidate order without explicit owner approval.
6. Do not remove or weaken the five-slot cap, mutual preference checks, block/report protections, account-deletion behavior, email verification or production startup safeguards as an incidental refactor.
7. Do not enable identity verification until secure evidence capture, provider/reviewer operations, privacy/retention and testing are in place.
8. Do not build subscriptions, payments, AI services or Speed Dating infrastructure before the business question is researched and the owner selects a model.
9. Before code changes: inspect current branch/status, read the relevant implementation and tests, define the smallest coherent change, and add regression coverage.
10. Run relevant tests and audits before committing. Do not push untested/intermediate changes. Use atomic commits and verify the deployed result when deployment is part of the task.
11. Update this README and `RELEASE_DECISIONS.md` when the product's actual state or an owner decision changes.
12. If a task requires an owner decision, explain the exact decision and its consequences instead of guessing.

---

## 13. Source-of-truth documents

- [Backend implementation guide](./backend/README.md)
- [Release decisions and operational checklist](./RELEASE_DECISIONS.md)
- [Play Store listing draft](./PLAY_STORE_LISTING.md)
- [Play Store Data Safety checklist](./PLAY_STORE_DATA_SAFETY.md)
- [Privacy Policy draft](./privacy.html)
- [Terms of Service draft](./terms.html)

**Bottom line:** Honesty has a substantial working prototype and a functioning live-account beta with real matching, messaging and safety foundations. It does not yet have a validated business model or the complete operations, verification, push, payment and launch readiness needed to call it a mature commercial dating service.
