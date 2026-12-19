# Honesty — deferred release decisions

These items are intentionally recorded for the next owner review. No legal or product choices below have been made on the owner's behalf.

## Legal identity and contact

1. What public email address should users use for privacy requests and support?
2. What legal name should be listed as the app operator/data controller?
3. Which jurisdiction and governing-law clause should the Terms of Service use?

## Data handling and retention

4. Which region hosts the Render database, and what are the actual provider log-retention and backup-retention periods?
5. Confirm the database's encryption-at-rest arrangement from Render/provider documentation. Do not claim it until verified.
6. Safety reports currently remain after account deletion in anonymized form, with their reason, free-text description, status and timestamp retained. There is no automatic expiry. Choose a retention period or explicitly approve this behavior.
7. Review whether free-text report descriptions should be scrubbed for personal information before retention.

## Identity verification and moderation

8. The verification form currently records only a selected method, request status and reviewer note. It does not securely collect ID/passport images or selfie evidence. Decide whether to build an evidence-upload and review process or disable/rename the verification choices until it exists.
9. Configure a strong `ADMIN_REVIEW_TOKEN` in Render before using the moderation console. The token must remain outside Git and URLs.
10. Decide who will review safety reports and verification requests, and how quickly reports should be handled.

## Product scope and operational behavior

11. Current discovery supports male/female profile categories and opposite-sex matching. Confirm whether this is the intended launch scope.
12. Discovery uses a balanced pool. Confirm that the current balance rule is intentional and acceptable for a small initial user base.
13. Conversations expire after 48 hours without a new message. Confirm this is the intended retention and UX rule.
14. The app polls for updates while open but has no push-notification service for background delivery. Decide whether push notifications are required for launch.
15. Rate limiting defaults to in-memory storage. Configure shared Redis/Valkey storage before running multiple backend instances.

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
