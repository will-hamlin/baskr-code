# baskr Server installer

Installs baskr Server on one computer with Docker Compose. People then connect to it from the desktop app or a web client. To run everything on your own computer instead, including the web interface, use `setup.sh` or `setup.cmd` in the project folder.

You need Docker with Compose v2, Python 3.11 or newer, and an Anthropic API key. Running without sign-in also needs Docker Engine 28.0.0 or newer. The installer uses only the Python standard library.

```bash
bash installers/server/install-server.sh      # macOS or Linux
```

```powershell
.\installers\server\install-server.cmd        # Windows
```

This opens a setup wizard in your browser. The wizard listens on 127.0.0.1 only and closes when you finish.

The terminal prints the wizard address, which ends in `#launch=` and a random launch code. The wizard refuses every request without that code, so other accounts and programs on the computer cannot use it. Keep the address private. If you reload the page, it asks for the code again.

After an installation, the wizard shows the operator token, invite code, and connection link for 10 minutes. Then it clears them from memory and closes.

## Modes

| Flag | What it does |
|---|---|
| `--wizard` | Opens the setup wizard. This is the default. |
| `--cli` | Asks the same questions in the terminal, and hides API keys as you type. |
| `--non-interactive` | Uses flags and environment variables only. |
| `--dry-run` | Validates and prints the plan. Never runs Docker, and writes files only with `--output-dir`. |
| `--demo-mode` | Simulates an installation with fictional credentials. Works with every mode. |

On a remote server without a browser, use `--cli`. You can also start the wizard with `--no-browser --port 8799` and open an SSH tunnel: `ssh -L 8799:127.0.0.1:8799 your-server`. Then open the full address that the installer printed, including the part after `#`.

## Flags

| Flag | Default |
|---|---|
| `--port` | Any free port. This is the wizard's own port. |
| `--no-browser` | Off. Prints the wizard address without opening it. |
| `--output-dir` | The project folder. |
| `--server-name` | `baskr Server` |
| `--deploy-mode` | `local`. Other values: `lan`, `public_https`. |
| `--bind-host` | `127.0.0.1`, or `0.0.0.0` for `lan`. The other modes accept a loopback address only, except that `--enable-caddy-tls` always uses `127.0.0.1` and ignores this value. |
| `--server-port` | `8000` |
| `--public-server-url` | `http://127.0.0.1:<port>` for `local`. Required otherwise. Scheme, hostname, and optional port only, with no path. |
| `--cors-allowed-origins` | None. Comma-separated web client origins. |
| `--embedding-provider` | `ollama`. Other value: `openai`. |
| `--contact-email` | None. Sent to paper sources with each request. |
| `--auth-mode` | `token_and_invite`. Other value: `local_open`. |
| `--operator-name`, `--operator-contact` | None |
| `--enable-caddy-tls` | Off |

API keys have no flags, because other users can see arguments in the process list. Set `ANTHROPIC_API_KEY` and, for OpenAI embeddings, `OPENAI_API_KEY`:

```bash
export ANTHROPIC_API_KEY=...
bash installers/server/install-server.sh --non-interactive \
  --deploy-mode public_https --enable-caddy-tls \
  --public-server-url https://baskr.example.org
```

The exit code is 0 on success, 1 when a step fails, and 2 when the settings are not valid.

## Access

With `token_and_invite`, the installer prints an operator token, a single-use invite code, and a connection link that contains the invite. Save the operator token: the server stores only its hash. The invite expires after 30 days. The installer saves both in one database transaction. If that step fails, neither is saved, and an earlier operator token keeps working.

`local_open` turns sign-in off. The installer refuses it unless all of these are true:

- The server is in `local` mode on 127.0.0.1.
- Every web client origin is on `localhost`, `127.0.0.1`, or `[::1]`.
- Docker Engine is 28.0.0 or newer. Older versions can expose a port published on 127.0.0.1 to other devices on the same network. Upgrade Docker Engine, or use `token_and_invite`.

`lan` mode uses plain HTTP between the server and whatever connects to it. Use it on a trusted network or over Tailscale only. To accept Tailscale connections only, set `--bind-host` to this computer's Tailscale address. Docker publishes ports past some host firewalls, including ufw.

## Files

| File | Contents |
|---|---|
| `.env.server` | All settings, the database password, and API keys. Do not commit or share it. |
| `Caddyfile.server` | The HTTPS configuration, rendered from `Caddyfile.server.example`. |

On macOS and Linux only your account can read `.env.server`. On Windows it has the permissions of its folder.

You can add other backend settings, such as `DIGEST_SMTP_HOST`, to `.env.server`. Running the installer again keeps them, along with the database and its password. It replaces the settings listed above and the operator token, and creates another invite code. Keep the same embedding provider unless you want the search indexes rebuilt.

## Automatic HTTPS

`--enable-caddy-tls` starts Caddy, which obtains and renews a certificate. Before installing, point the domain's DNS record at this computer, and open ports 80 and 443. The server port itself stays on 127.0.0.1. Caddy logs request paths without query strings, because digest links carry a token there.

The server needs each visitor's address for its rate limits, and Caddy forwards it. The server accepts forwarded addresses from Caddy only:

- Caddy and the server share a dedicated Docker network, `baskr-proxy` (172.31.240.0/28), where Caddy always has the address 172.31.240.10.
- The installer sets `FORWARDED_ALLOW_IPS=172.31.240.10`, so forwarded addresses from any other source are ignored. Do not set it to `*`, which would let a client choose its own address.
- Caddy is not on `baskr-net`, so it cannot reach Postgres, Redis, or Ollama.

When you run the installer again without `--enable-caddy-tls`, it removes the Caddy container and confirms that Caddy is not running before it starts the server. The certificates stay in the `caddy_data` and `caddy_config` volumes.

With your own reverse proxy, use `public_https` without this flag, and forward HTTPS traffic to 127.0.0.1 on the server port. If the proxy runs on another computer, use `lan` with your `https://` URL, and set `--bind-host` to this computer's address on a trusted network. The part between the proxy and the server is not encrypted. An `https://` URL turns the API documentation pages off in every mode.

## Manage the server

Run these in the project folder.

```bash
alias baskr-compose='docker compose -f compose.server.yml --env-file .env.server --profile ollama --profile tls'
baskr-compose ps
baskr-compose logs server
baskr-compose down
baskr-compose exec server python -m scripts.create_invite
baskr-compose exec -T postgres pg_dump -U postgres -d baskr -Fc > baskr.dump
```

`down` keeps your data. Adding `--volumes` deletes it permanently.

To start the server again or change its settings, run the installer, not `baskr-compose up`. The alias selects every profile, so `up` would also start Ollama and Caddy.

## Troubleshooting

- **Docker did not respond.** Start Docker Desktop and wait until it is running. On Linux, run `sudo systemctl start docker`, and check that your account may use Docker.
- **The port is in use.** Choose another server port, or stop the program that uses it.
- **A database exists, but its password does not.** Postgres keeps the password from its first start. Restore the old `.env.server`. If you do not need the data, delete the volume named in the message.
- **The server does not become healthy.** Read `logs server`. An invalid setting stops the server at startup, and the log names it. The server counts as healthy only when Postgres and Redis are up and the scheduler is running.
- **Docker cannot create the baskr-proxy network.** Another network on this computer already uses 172.31.240.0/28. Remove or renumber that network, then run the installer again.
- **Caddy has no certificate.** Read `logs caddy`. Check that the domain points at this computer, and that ports 80 and 443 are open.
- **A web client cannot connect.** Add its exact origin, such as `https://app.example.org`, to the web client addresses. A client served over HTTPS cannot reach a server that uses plain HTTP.

## Tests

```bash
python -m pytest -q installers/server/tests
```

To also test the credentials transaction against a real database, set `TEST_DATABASE_URL` to a throwaway Postgres database.

[`tests/smoke.sh`](tests/smoke.sh) installs a real server with Docker on Linux, checks it from the outside, installs again on top of it, and erases it. It refuses to start where a baskr server is already installed.
