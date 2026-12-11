# Connect GitHub and open a modernization PR

The GitHub tab in the PR export dialog now supports reusable account connections. This is separate from signing in to BaseLineX with GitHub: sign-in establishes identity; a repository token authorizes reading and writing selected repositories.

## User workflow

1. Sign in to BaseLineX and run modernization on a module.
2. Open **Export PR → GitHub**.
3. Create a fine-grained GitHub personal access token for the repositories you intend to update, granting **Contents: read and write** and **Pull requests: read and write**. Organization approval may be required. See [GitHub contents permissions](https://docs.github.com/en/rest/repos/contents#create-or-update-file-contents) and [GitHub PR permissions](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request).
4. Paste the token into the password field and click **Connect GitHub**. The server validates the account and saves an encrypted credential. The browser clears the field.
5. Select a writable repository. Its default branch is filled automatically; the base branch can be edited.
6. Review the modernization result and choose whether to include the generated regression test.
7. Click **Create GitHub PR**. The existing exporter creates a new branch, commits the module and optional test file, opens a PR, and returns a link. Review and merge it on GitHub.
8. Use **Disconnect** to remove the saved credential. This removes BaseLineX's stored connection; it does not revoke the token at GitHub.

The existing one-time token workflow is still available without saving a connection. Reusable connections require a BaseLineX user session and cannot be attached to an operator API key alone.

The current export flow handles one modernization report and its optional test suite per PR. Connecting an account does not change public GitHub imports into private-repository imports. Private source can be supplied through a ZIP; the connected token can publish to a permitted private repository.

## Operator setup

Saved credentials use authenticated encryption (Fernet) and are scoped by user, organization, and workspace. Tokens are not returned by connection/status/repository APIs. Repository write access is rechecked before using a saved connection to create a PR.

In cloud mode, configure a stable **BASELINEX_TOKEN_ENCRYPTION_KEY** (the older `BASELINEX_CONNECTION_ENCRYPTION_KEY` alias is accepted) in the hosting secret configuration. Generate it once in a trusted terminal:

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep this key across deployments, protect backups, and use durable database storage. Losing or changing the key requires reconnecting accounts. The cloud service refuses to save connections without a valid configured key.

Local development generates a restricted-permission `connection-storage.key` beside the audit database when no key is configured. Keep it out of version control. The default artifacts directory is already ignored.

## API

- `GET /api/github/connection`: connected state and GitHub login, without credential material.
- `POST /api/github/connection`: validate and save a token for the active signed-in user.
- `DELETE /api/github/connection`: remove that user's saved credential.
- `GET /api/github/repositories?page=1`: paginated writable, unarchived repositories visible to the token.
- `POST /api/modernize/create-github-pr`: omit `github_token` to use the active user's connection; supplying a token retains one-time use.

## Verification limits

Automated tests exercise GitHub through a mock transport and mock the final exporter for the connection integration test. The existing exporter has its own mocked REST tests. No live credentials were supplied and no real branch or PR was created during implementation.
