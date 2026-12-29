# Wahoo SYSTM MCP on AWS Lambda

Hosts the [Wahoo SYSTM MCP server](https://github.com/joaodrp/wahoo-systm-mcp) by João Pereira on AWS Lambda, so you can use it from claude.ai on the web and from the Claude mobile app, without a computer running a local server. Several people can share one deployment.

The MCP tools come from `wahoo-systm-mcp`; see its README for what they do. This repository adds the sign-in and the hosting:

- **Sign-in:** each person signs in with their own Wahoo SYSTM email and password, on a page the server shows the first time they connect. The server checks the password with Wahoo SYSTM before granting access. claude.ai connectors only support OAuth or no authentication, so this includes a small OAuth server.
- **Who can connect:** only the Wahoo SYSTM emails on your allowlist. Nobody has to send you their password.
- **Data:** each person's tools act on their own Wahoo SYSTM account, so they only see their own calendar, profile and tests, and those of athletes who share their account with them.
- **Coaching:** athletes can share their account with their coach through an invitation link. The coach then gets `coach_` tools for their calendar, profile and fitness tests. See [Coaching](#coaching).
- **Secrets:** nothing is stored for the people who sign in. Their Wahoo credentials travel inside the OAuth tokens Claude holds for their connection, encrypted (AES-GCM) with a key that only the server has. That signing secret and the allowlist are encrypted SSM Parameter Store values, so they never appear in the function's configuration or in this repository. The exception is an athlete who shares their account with a coach: their password is stored, encrypted, in Parameter Store.
- **Cost:** normally $0, within Lambda's always-free allowance (1M requests and 400,000 GB-seconds a month). Set up an AWS budget alert anyway.

## One-time setup

1. Install [uv](https://docs.astral.sh/uv/), the AWS CLI, the SAM CLI and, optionally, [just](https://just.systems). Then sign in with a default region. On Windows:
   ```bash
   winget install astral-sh.uv
   winget install Amazon.AWSCLI
   winget install Amazon.SAM-CLI
   aws configure        # or: aws login
   ```
2. Allow your own Wahoo SYSTM email. The first time, this also creates the signing secret.
   ```bash
   just users allow you@example.com
   ```
3. Build and deploy. Confirm the changeset when asked; the output ends with `McpServerUrl`.
   ```bash
   just deploy
   ```
4. In claude.ai, go to **Settings → Connectors → Add custom connector** and paste the `McpServerUrl` exactly (it ends in `/mcp`). Click **Connect**, then sign in with your Wahoo SYSTM email and password on the page that opens. The connector then works on web and mobile. Claude renews its access automatically, and you'll only be asked to sign in again after 90 days without use or after changing your Wahoo SYSTM password.

Without `just`, run the commands directly:

| With `just` | Without |
|-------------|---------|
| `just users <command>` | `uv run python -m wahoo_systm_mcp_lambda.admin <command>` |
| `just deploy` | `uv run python scripts/build_lambda.py`, then `sam deploy` |
| `just serve` | `uv run --env-file .env python -m wahoo_systm_mcp_lambda` |

## Adding someone

1. Allow the email they use for Wahoo SYSTM:
   ```bash
   just users allow their_email@example.com
   ```
2. Send them the `McpServerUrl` (`sam list stack-outputs` shows it again). They add the connector in their own claude.ai account (step 4 above) and sign in with their own Wahoo SYSTM email and password.

Their password passes through your server each time Claude uses the connector, so only add people who trust you to run it.

## Coaching

Wahoo SYSTM has no way to give a coach access to someone's account, so the server signs in as the athlete, with a password it stores.

1. Make an invitation link. Add `--coach their_email@example.com` if more than one person can sign in to your server.
   ```bash
   just users invite Sam
   ```
2. Send it to the athlete. It works for 7 days. The page tells them what their coach will be able to do and that their password is stored, and asks them to sign in to Wahoo SYSTM. They don't need Claude, and they don't have to be on the allowlist.
3. Ask Claude about them by name, for example "What's on Sam's calendar this week?"

Each tool that acts on an account has a `coach_` version, such as `coach_get_calendar` and `coach_schedule_workout`, which takes the athlete's name; `coach_list_athletes` lists the names. They're separate tools because Claude keeps permission settings per tool, so allowing `remove_workout` on your own calendar doesn't allow `coach_remove_workout` on an athlete's.

Access ends when you run `just users remove-athlete Sam`, which deletes the stored password, or when the athlete changes their Wahoo SYSTM password. After a password change, a new invitation with the same name updates it.

## Other MCP clients

MCP is an open protocol, and nothing in the tools is specific to Claude. But the server only lets a client register if its OAuth callback URL is on a list, and by default that list holds only claude.ai's. To allow another client, look up its callback URL in its documentation and add it to the `RedirectUris` parameter in `samconfig.toml`, under `[default.deploy.parameters]`:

```toml
parameter_overrides = "RedirectUris=\"https://claude.ai/api/mcp/auth_callback,https://client.example/oauth/callback\""
```

Then run `just deploy`.

- The client has to support remote servers (Streamable HTTP) with OAuth, and register itself (dynamic client registration).
- The callback URL has to match exactly. A client whose callback changes, such as a local port picked at random, can't connect.
- Only Claude has been tested. The sign-in page and some error messages mention Claude whichever client connects.

## Day to day

| Task | Command |
|------|---------|
| Deploy code changes | `just deploy` |
| List who can sign in | `just users list` |
| Let someone sign in | `just users allow <email>` |
| Remove someone (signs them out) | `just users deny <email>` |
| Sign everyone out | `just users sign-out-all` |
| List who coaches whom | `just users athletes` |
| Invite an athlete | `just users invite <name>` |
| Stop coaching an athlete (deletes their password) | `just users remove-athlete <name>` |
| Show the connector URL | `sam list stack-outputs` |
| Remove everything | `just users remove-athlete` for each athlete, `sam delete`, then `aws ssm delete-parameters --names /wahoo-systm-mcp/SIGNING_SECRET /wahoo-systm-mcp/ALLOWED_EMAILS` |

Lambda reads the allowlist and the secret once per cold start, so every change to them also replaces the function's running instances. That way a change takes effect immediately.

## How it works

- The server keeps no sessions, so any Lambda instance can answer any request. Each instance signs in to Wahoo SYSTM once per person and reuses that sign-in for up to an hour.
- Failed sign-ins are limited to 5 per email per 15 minutes on each instance.
- The function runs uvicorn under the [AWS Lambda Web Adapter](https://github.com/awslabs/aws-lambda-web-adapter). `scripts/build_lambda.py` packages Linux arm64 wheels from `uv.lock`, so it builds on Windows, macOS or Linux without Docker.
- The AWS stack, function and SSM parameters are named `wahoo-systm-mcp`, without `-lambda`. Renaming them would create a new deployment with a new URL.

## Security

The Wahoo SYSTM passwords of people who sign in are never written to disk or a database. They exist only inside the OAuth tokens Claude holds for each connection, encrypted with a key derived from the signing secret in SSM. Anyone holding both a token and the signing secret could read the password inside it, so keep your AWS account secure. `just users sign-out-all` replaces the secret.

Passwords of athletes who share their account with a coach are stored, as SecureString parameters under `/wahoo-systm-mcp/coaching/`. Anyone who can read those parameters in your AWS account can read the passwords. The function can add and overwrite them, but can't change the allowlist or the secret. Replacing the secret doesn't delete them, but cancels invitation links that haven't been used yet.

A single token can't be revoked. Removing an email from the allowlist signs that person out, and replacing the secret signs out everyone.

## Development

```bash
uv sync
just test
just check
just audit
```

To run the server locally, copy `.env.example` to `.env`, fill it in and run `just serve`. It listens on `http://localhost:8000/mcp`. To connect MCP Inspector, add its callback to `OAUTH_REDIRECT_URIS` (see `.env.example`). Coaching needs Parameter Store, so it isn't available locally.

These environment variables apply to the local server:

| Variable | Description |
|----------|-------------|
| `MCP_SIGNING_SECRET` | Encrypts the tokens (at least 32 characters) |
| `MCP_ALLOWED_EMAILS` | Comma-separated Wahoo SYSTM emails allowed to sign in |
| `PUBLIC_URL` | Public origin (default: `http://localhost:<HTTP_PORT>`) |
| `OAUTH_REDIRECT_URIS` | OAuth callbacks clients may register (default: claude.ai's) |
| `HTTP_HOST`, `HTTP_PORT` | Where to listen (default: `127.0.0.1`, `8000`) |

### The `wahoo-systm-mcp` dependency

`wahoo-systm-mcp` isn't on PyPI, so `pyproject.toml` pins it to a Git commit. For now that is the `integration` branch of [a fork](https://github.com/NetworkAndSoftware/wahoo-systm-mcp): the original's `main` plus pull requests [#34](https://github.com/joaodrp/wahoo-systm-mcp/pull/34), [#35](https://github.com/joaodrp/wahoo-systm-mcp/pull/35), [#36](https://github.com/joaodrp/wahoo-systm-mcp/pull/36) and [#37](https://github.com/joaodrp/wahoo-systm-mcp/pull/37). To update it, change `rev` in `pyproject.toml` and run `uv lock`.

## License

[MIT](LICENSE)
