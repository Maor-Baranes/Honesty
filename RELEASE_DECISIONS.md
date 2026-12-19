# Honesty — deferred release decisions

These items are intentionally recorded for the next owner review. No legal or product choices below have been made on the owner's behalf.

## Legal identity and contact

1. What public email address should users use for privacy requests and support?
2. What legal name should be listed as the app operator/data controller?
3. Which jurisdiction and governing-law clause should the Terms of Service use?

## Data handling and retention

4. The app connects to an external Neon Postgres project; Render itself is in Ohio, but the Neon project's region and plan are not visible from Render and remain unverified. Neon fixes a project's region at creation; verify it in Neon Console or from the connection hostname. Neon point-in-time history defaults/limits are plan-specific: Free 6 hours; Launch 1 day default, up to 7 days; Scale 1 day default, up to 30 days. This history window is not the same as a scheduled snapshot-backup policy. Confirm the actual plan, configured history window, and any scheduled/manual snapshots in Neon Console. [Neon region documentation](https://neon.com/docs/import/region-migration) · [Neon history-window documentation](https://neon.com/docs/postgres/backup-restore/history-window)
5. Neon documents mandatory SSL/TLS for connections and AES-256 encryption for data stored on NVMe volumes. It supports `verify-full` certificate/hostname validation. This confirms Neon's documented platform baseline, not the exact cloud provider, project configuration, or SSL mode used by this project; verify those in Neon Console and the connection settings before making project-specific claims. [Neon security overview](https://neon.com/docs/security/security-overview)
6. Safety reports currently remain after account deletion in anonymized form, with their reason, free-text description, status and timestamp retained. There is no automatic expiry. Choose a retention period or explicitly approve this behavior.
7. Review whether free-text report descriptions should be scrubbed for personal information before retention.

## Identity verification and moderation

8. Identity verification is currently disabled in the app. Decide whether to integrate a reputable verification provider or build a secure evidence-upload and review process before re-enabling requests or badges.
9. Configure a strong `ADMIN_REVIEW_TOKEN` in Render before using the moderation console. The token must remain outside Git and URLs.
10. Decide who will review safety reports and verification requests, and how quickly reports should be handled.

## Product scope and operational behavior

11. Current discovery supports male/female profile categories and opposite-sex matching. Confirm whether this is the intended launch scope.
12. Discovery uses a balanced pool. Confirm that the current balance rule is intentional and acceptable for a small initial user base.
13. Conversations expire after 48 hours without a new message. Confirm this is the intended retention and UX rule.
14. The app polls for updates while open but has no push-notification service for background delivery. Decide whether push notifications are required for launch.
15. Rate limiting defaults to in-memory storage. Render currently runs one backend instance, so this is acceptable for the present single-instance setup; configure shared Redis/Valkey before scaling to multiple instances.

## Release validation

16. Test actual email verification, password reset and external account deletion with a real production mailbox/provider, not only mocked CI emails.
17. Test the signed Android build on physical devices and multiple Android versions, including keyboard behavior, file/photo picker, navigation, network loss/recovery and notification expectations.
18. Capture Play Store screenshots and prepare the feature graphic.
19. Complete the Play Console content-rating questionnaire and Data Safety form from the final implementation.
20. Replace legal placeholders and have the final policy/terms reviewed before submission.

## Current technical facts

- Public Privacy Policy draft: https://maor-baranes.github.io/Honesty/privacy.html
- Public Terms draft: https://maor-baranes.github.io/Honesty/terms.html
- External account deletion request URL: https://maor-baranes.github.io/Honesty/delete-account.html
- Private moderation console: https://maor-baranes.github.io/Honesty/moderation.html
- The Android CI builds a signed AAB and verifies its signature. No Google Play upload has been performed.
- Render backend service: free plan, Ohio region, one instance; the latest live deploy is commit `926ee3ae588c674fac9a8193d8d0def317263baf` (2026-12-19).
- Render's HTTP health-check path is currently blank (TCP-only readiness checks). The app exposes `/api/health`, but Render is not yet configured to call it.
- `ADMIN_REVIEW_TOKEN` is not currently configured in the Render environment, so the private moderation console still needs an owner-supplied/generated secret before use.
- Latest verified CI: 73 backend tests passed, 1 skipped; PostgreSQL row-lock/concurrency test passed; CodeQL passed for Python and JavaScript; npm audit and Android compatibility/privacy checks passed. The signed Android AAB and APK artifacts were produced; no Play Store upload was performed.
- Discovery loading was tightened without changing candidate eligibility, ranking, or order: balanced-cohort scans select only the fields they need; incoming-interest slot counts are fetched in two grouped queries (covered by a constant-query regression test); like/pass metrics are aggregated in one compact query rather than loading full Profile objects (covered by a rate-equivalence/query-count test).

