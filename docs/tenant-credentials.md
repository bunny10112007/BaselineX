# Tenant credential migration

Cloud automation: generate a high-entropy API key locally, compute its SHA-256 digest, and set BASELINEX_SCOPED_API_KEYS in the server secret environment to a JSON object such as:

```json
{"<64 lowercase hex digest>":{"org_id":"<actual tenant ID>","workspace_id":"<actual workspace ID>","actor":"ci"}}
```

Use the original API key in the client's Authorization: Bearer or X-API-Key header. Scope is derived server-side and ignores caller-supplied tenant headers and audit query parameters. Multiple keys may be mapped to one tenant. To revoke a key, remove its digest and redeploy. Never commit plaintext keys. Cloud mode rejects the previous unscoped BASELINEX_API_KEYS. Local development retains legacy behavior.

Browser sign-in uses the existing HttpOnly SameSite cookie (Secure in cloud). Old localStorage credential fields are removed on load; API/LLM keys are memory-only and must be re-entered after refresh. Rotate any previously persisted API keys; an HttpOnly cookie does not protect against all XSS or CSRF risks.

New self-service registrations never join existing organizations based on a matching name. Existing users and audit records are not modified. Before deployment, securely audit the users table for org/workspace pairs shared by unrelated accounts and reconcile them with a verified owner; do not automatically assign historic records to an arbitrary account. Also verify existing GitHub integrations: the server-wide GitHub token and webhook tenant routing still require separate authorization hardening.
