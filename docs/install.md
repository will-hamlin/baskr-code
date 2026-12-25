# Install baskr

baskr has two parts. The server collects and screens papers. Clients show you the results. Choose the setup that fits:

| You want to | Do this |
| --- | --- |
| Run baskr for a lab, or reach it from several devices | [Install a server](#install-a-server), then [a client](#install-a-client) |
| Join a server that someone else runs | [Install a client](#install-a-client), then [connect](#connect) |
| Use baskr alone on one computer, without sign-in | [Run everything on one computer](#run-everything-on-one-computer) |

There is no central baskr service. Every server is run by the people who use it.

Three guides show each step with screenshots:

- [Server installer](guides/server-installer.md)
- [Client installer](guides/client-installer.md)
- [Connecting server and client](guides/connecting-server-and-client.md)

Download and extract the project or clone it with Git, and run every command below in the project folder.

## Install a server

You need Docker with Compose v2, Python 3.11 or newer, and a funded Anthropic API key. Anthropic bills for classification and other Claude requests.

**macOS or Linux**

```bash
bash installers/server/install-server.sh
```

**Windows** (PowerShell or Command Prompt)

```powershell
.\installers\server\install-server.cmd
```

The Setup Wizard opens in your browser and has five steps: Check, Server and network, AI providers, Security, and Install and connect. At the end, save the operator token. The server stores only its hash, and the wizard clears it after 10 minutes.

On a machine without a browser, add `--cli`. For unattended setup, add `--non-interactive`, and set `ANTHROPIC_API_KEY` in the environment. API keys have no flags, because other users can see arguments in the process list.

| Who can reach it | Setting | Address |
| --- | --- | --- |
| Only this computer | `local` (default) | `http://127.0.0.1:8000` |
| A trusted network or Tailscale | `lan` | Plain HTTP at an address you choose |
| Anyone with a token or an invite | `public_https` | Your domain, with automatic HTTPS from Caddy or your own reverse proxy |

PostgreSQL, Redis, and Ollama stay on a private Docker network in every mode. The [server installer reference](../installers/server/README.md) covers all flags, backups, HTTPS, and troubleshooting.

To update a Git checkout, run `git pull --ff-only`, then run the installer again with the same settings. It keeps the database, and replaces the operator token.

## Install a client

The desktop app needs Node.js 22.12 or newer. The local web client also accepts Node.js 20.19 or newer in the 20 series.

| Client | macOS or Linux | Windows |
| --- | --- | --- |
| Desktop app | `bash installers/client/install-client.sh` | `.\installers\client\install-client.cmd` |
| Local web client | `bash installers/client/install-web-client.sh` | `.\installers\client\install-web-client.cmd` |

The desktop script builds the app from this checkout and starts it. Add `--build-installer` (`-BuildInstaller` on Windows) to create an installer for your system instead: `.exe`, `.dmg`, `.AppImage`, or `.deb`. `baskr://connect` links open the installed app, not the one the script starts. The builds are unsigned, so Windows and macOS warn before the first start.

The local web client opens at `http://127.0.0.1:4173`. The [client installer reference](../installers/client/README.md) covers all options.

## Connect

1. Open the `baskr://connect` link, or enter the server address on the connect screen.
2. Choose **Test connection** to check the server.
3. Redeem your invite code and name your workspace, or paste an access token.
4. Save the new access token. It is the only way back into your workspace.

A browser can connect only if both of these are true. The desktop app needs neither.

- The server lists the web client's exact origin, such as `http://127.0.0.1:4173`, in `CORS_ALLOWED_ORIGINS`. The Setup Wizard asks for these addresses.
- The server uses HTTPS if the web client does. Browsers block plain HTTP requests from an HTTPS page, except to the same computer in some browsers.

Operators create, list, and revoke further invites on the **Team & access** page.

## Run everything on one computer

`setup.sh` and `setup.cmd` start the server, its data stores, and the web page together, for one person and without sign-in. This stack is separate from the one above, and they do not share data.

Install and start Docker Desktop with Linux containers, or start Docker Engine with the Compose v2 plugin on Linux. Docker Engine must be 28.0.0 or newer, because this setup has no sign-in and older versions can expose its port to other devices on your network. Upgrade Docker before you update an existing installation. Have a funded Anthropic API key ready. Ollama computes embeddings on your computer.

**Windows** (PowerShell or Command Prompt)

```powershell
.\setup.cmd
```

**macOS or Linux**

```bash
bash setup.sh
```

Paste the key when prompted. Setup saves it in the gitignored `backend/.env`, starts Ollama, displays the embedding model download, builds baskr, waits for the API, and opens the workspace at http://127.0.0.1:5173. Add your research context to start screening. Subsequent runs reuse your key and downloaded model. On Windows the wrapper runs the script with a process-specific execution policy.

For unattended setup, export `ANTHROPIC_API_KEY` (PowerShell uses `$env:ANTHROPIC_API_KEY`) before running the same launcher. A saved key takes precedence. On Windows, `.\setup.cmd -DryRun` checks installer files without starting Docker.

The containers share the Ollama network namespace so the backend can use its loopback-only embedding endpoint. Only the frontend port is published to the host, at 127.0.0.1:5173.

This stack runs with `AUTH_DISABLED=true`, so the backend answers loopback hosts only and accepts changes only from the origins in `CORS_ALLOWED_ORIGINS`. `compose.yml` sets that to `http://localhost:5173,http://127.0.0.1:5173`. The backend refuses to start if the list contains an address that is not on this computer.

### Manage your installation

Run these commands in the same project folder.

- **Stop** with `docker compose down`. Postgres, Redis, and the model cache use named volumes. Run setup again to reopen baskr.
- **Update** a Git checkout with `git pull --ff-only`, then rerun setup. For a ZIP installation, extract the new version and copy your private `backend/.env` into it before running setup. Both use the same Compose project name.
- **Back up** the durable research data while baskr is running. Use the two commands below. Store the dump and a private copy of your key somewhere outside the project folder.

```sh
docker compose exec -T postgres pg_dump -U postgres -d baskr -Fc -f /tmp/baskr.dump
docker compose cp postgres:/tmp/baskr.dump ./baskr.dump
```

- **Uninstall permanently** with `docker compose down --volumes`. This deletes local research data, working indexes, and downloaded model weights. Delete the project folder to remove the saved API key.

### Troubleshooting

If the terminal cannot find Docker, install Docker Desktop and reopen the terminal. If Docker cannot connect to its daemon, open Docker Desktop and wait for the engine to start. On Linux Engine use `sudo systemctl start docker`.

If the model download is interrupted, restore your internet connection and rerun setup. If startup fails, run `docker compose ps -a` and `docker compose logs backend frontend redis postgres ollama`. If port 5173 is occupied, stop the previous baskr development server or other application using that port and rerun setup. If a browser does not open, enter http://127.0.0.1:5173 manually.

Setup diagnostics show pending classifications. After Redis loss the backend can rebuild the paper search index from PostgreSQL. Keep PostgreSQL backups for recovery.
