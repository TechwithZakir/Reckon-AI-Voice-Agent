# Security

- **Accounts.** Every person has their own username, a scrypt-hashed password, a role (viewer, QA reviewer, supervisor, administrator) and sessions that are stored only as hashes. Lockout after repeated failures; the first administrator is created on first start; changing a role or deactivating someone ends their sessions at once. OIDC single sign-on is supported; static tokens only if you explicitly allow them for development.
- **Keys.** API keys entered on the Integrations page are stored encrypted (Fernet, with a master key from `APP_SECRET_KEY` or a local key file) and never shown again. Secret values are never written to the audit log.
- **Roles.** Each page and API route has a minimum role; transcripts and recordings are for QA reviewers and above.
- **Audit log.** Every change made through the console, with who made it. Listening to a recording is logged too.
- **Calls.** Verification code before any customer data, ownership checks on every id, confirmed writes only, limits on codes per number, a kill switch, and outbound dialing limits. See [How a call works](How-a-call-works).
- **Network.** The API listens on localhost behind a reverse proxy in the Ubuntu layout; recordings kept in a folder are served only through short-lived signed links.
- **Retention.** Transcripts and recordings are deleted after configurable periods (the defaults, 365 and 90 days, are placeholders for your lawyer to set).

Never commit real keys: `.env`, `*.key`, `*.pem` and the `.local/` folder are ignored by git.
