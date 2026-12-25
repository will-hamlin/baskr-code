# Install a baskr server

This guide takes you through the server installer, one screen at a time. The server collects papers, screens them, and stores the results. People then connect to it from the desktop app or a web client.

If you want baskr on one computer only, without sign-in or separate clients, the [one-computer setup](../install.md#run-everything-on-one-computer) is simpler.

The pictures show example names, addresses, and codes. They were taken on Windows with a stand-in for Docker, so the log lines are samples. Your log will be longer.

## Before you start

You need:

- **Docker with Compose v2**, installed and running. Docker Desktop includes both. On Linux, install Docker Engine and the `docker-compose-plugin` package.
- **Python 3.11 or newer.** The installer needs no other Python packages.
- **A funded Anthropic API key.** Anthropic bills it when Claude reads papers.
- **The complete baskr project folder**, cloned with Git or downloaded and extracted.

For a public server you also need a domain name that points at the computer, with ports 80 and 443 open to the internet.

## Start the installer

Open a terminal in the project folder.

**macOS or Linux**

```bash
bash installers/server/install-server.sh
```

**Windows** (PowerShell or Command Prompt)

```powershell
.\installers\server\install-server.cmd
```

The Setup Wizard opens in your browser. The terminal prints its address:

```text
baskr Server installer: http://127.0.0.1:52941/#launch=<launch code>
Launch code, if the page asks for it: <launch code>
Keep both private, and keep this window open until you finish. Press Ctrl+C to stop.
```

If no page opens, copy the whole address into a browser on the same computer. The launch code keeps other people and programs on the computer out of the wizard. If you reload the page, it asks for the code again.

## Step 1: Check

The wizard checks that Docker is ready, that port 8000 is free, and that the project files are complete. It changes nothing yet.

![Step 1, Check this computer. Seven checks, including Docker, Docker Compose v2, port 8000, and installer files, all show Ready.](images/server/step-1-check.png)

- **Ready** means the check passed.
- **Note** is information. You can continue.
- **Needs attention** must be fixed first. The exception is a busy port, because you can choose another one in step 2.

This is the same page on a computer without Docker. Each problem comes with a fix. After you install Docker, open a new terminal and start the installer again. For other fixes, choose **Recheck**.

![Step 1 without Docker. Docker, Docker Compose v2, and Docker is running show Needs attention with instructions, and the Continue button is disabled.](images/server/step-1-docker-missing.png)

## Step 2: Server and network

Enter a name that people will recognize when they connect. Then choose who can reach the server:

| Choice | Pick it when | Server URL |
| --- | --- | --- |
| **Local** | You use the server from this computer only, or want to try baskr | Filled in for you |
| **LAN / Tailscale** | Other devices on a network you trust need it | This computer's address, with the port |
| **Public HTTPS domain** | People connect over the internet | Your domain, starting with `https://` |

Keep port 8000 unless another program uses it.

**Web client addresses** lists the web clients that may connect from a browser. Enter `http://127.0.0.1:4173` if you plan to use the local web client. The desktop app needs no entry.

### Local

![Step 2 with Local selected. The server is named Example Lab, the port is 8000, the server URL is http://127.0.0.1:8000, and the web client address is http://127.0.0.1:4173.](images/server/step-2-server-local.png)

### LAN / Tailscale

Two fields need attention:

- **Listen address:** `0.0.0.0` accepts connections on every network this computer uses. To accept Tailscale connections only, enter the computer's Tailscale address.
- **Server URL:** the address that other devices use for this computer, such as `http://192.0.2.10:8000`.

This mode uses plain HTTP, so traffic is not encrypted unless it travels over Tailscale. Do not use it on a network you do not trust.

![Step 2 with LAN / Tailscale selected. A Listen address field appears with 0.0.0.0, and the server URL is http://192.0.2.10:8000.](images/server/step-2-server-lan.png)

### Public HTTPS domain

Leave **Set up HTTPS automatically with Caddy** on unless you run your own reverse proxy. Caddy then obtains and renews the certificate. Point the domain at this computer and open ports 80 and 443 before you install.

If you turn it off, your proxy must forward HTTPS traffic to 127.0.0.1 on the server port. The installer does not set up that proxy.

![Step 2 with Public HTTPS domain selected. The option to set up HTTPS automatically with Caddy is on, and the server URL is https://baskr.example.com.](images/server/step-2-server-public-https.png)

### If a value is refused

The wizard checks your entries when you choose **Continue**, and shows a message under each field that needs a change. Here the public server URL does not use HTTPS, and `*` would let any website connect.

![Step 2 with two refused values. Under the server URL: Public servers need an https:// URL. Under the web client addresses: Wildcards are not allowed. List each origin.](images/server/step-2-refused-values.png)

## Step 3: AI providers

**Embeddings** find the papers that are close to your research. Claude then reads those papers.

- **Local Ollama** is free and runs on this computer. It is the default.
- **OpenAI** needs an OpenAI API key, and paper text and research context are sent to OpenAI.

Choose with care. If you change the embedding provider later, the server has to rebuild its search indexes.

Paste your **Anthropic API key**. The wizard hides it unless you choose **Show**. The **contact email** is optional. It is sent to paper sources such as PubMed and arXiv, so they can reach you before they limit access.

![Step 3, Connect AI providers. Local Ollama is selected, the Anthropic API key is hidden, and the contact email is contact@example.com.](images/server/step-3-ai-providers.png)

## Step 4: Security

Keep **Token and invite codes**. You get an operator token, and everyone else joins with an invite code.

**Loopback single-user** turns sign-in off, so anyone using this computer has full access. It works only in Local mode, with web clients on this computer, and with Docker Engine 28.0.0 or newer.

The operator name and contact are optional. Anyone who can reach the server can see them.

Read the security summary before you continue. **Install server** starts the installation.

![Step 4, Choose how people sign in. Token and invite codes is selected. The security summary lists seven protections, each with a check mark.](images/server/step-4-security.png)

For a LAN server, sign-in is always on. The summary marks the points you need to take care of with an exclamation mark.

![Step 4 for a LAN server. Loopback single-user is not available. Two warnings say that port 8000 listens on every network interface, and that traffic uses plain HTTP.](images/server/step-4-security-lan.png)

## Step 5: Install and connect

The installer saves your settings in `.env.server`, downloads what it needs, builds the server, and starts it. The first installation takes the longest. Keep the page and the terminal window open.

![Step 5 during an installation. Five steps are done, Build and start the server is working, and two steps are waiting. The installation log is open below.](images/server/step-5-installing.png)

When every step shows **Done**, the page changes to **baskr Server is ready**.

![The finished installation. A card shows the server URL, the hidden operator token with Show and Copy buttons, the invite code, and the connection link. Every installation step shows Done.](images/server/step-5-ready.png)

### Save the operator token now

Choose **Copy** next to **Operator token**, and keep the token in a password manager. The server stores only a hash, so the token cannot be shown again. The page clears it after 10 minutes, or when you choose **Close installer**.

| Item | What it is for |
| --- | --- |
| **Operator token** | Your own sign-in. It lets you manage the server and invite people. |
| **Invite code** | Lets one person create a workspace. It works once and expires after 30 days. |
| **Connection link** | Opens the installed desktop app with the server address and the same invite code filled in. |

Give the invite code or the link to one person only, and never share the operator token. If you chose to run without sign-in, there is no token or invite code.

### Check that it worked

The installer finishes only after the server reports that its database, its cache, and its scheduler are running. To check again later, open your server URL with `/api/health` at the end, such as `http://127.0.0.1:8000/api/health`. A healthy server answers with `"status":"ok"`, `"postgres":"up"`, `"redis":"up"`, and `"scheduler":"running"`. If the scheduler is not running, the server answers but collects no papers. You can now close the installer. The server keeps running in Docker.

## Install without a browser

**In a terminal.** Add `--cli` to answer the same questions as text. API keys stay hidden as you type. The installer shows the plan and asks before it installs.

```bash
bash installers/server/install-server.sh --cli
```

**Unattended.** Add `--non-interactive` to use flags and environment variables only. API keys have no flags, because other users can see arguments in the process list. Add `--dry-run` first to check the settings without starting Docker:

```bash
export ANTHROPIC_API_KEY=...
bash installers/server/install-server.sh --non-interactive --dry-run \
  --deploy-mode public_https --enable-caddy-tls \
  --public-server-url https://baskr.example.com
```

In PowerShell, set the key with `$env:ANTHROPIC_API_KEY = "..."`, use `.\installers\server\install-server.cmd`, and put the command on one line.

The dry run prints the settings, a security summary, and the Docker commands. This is the summary:

```text
Security
  - Every request needs a token. The server stores only a hash of each token and invite code.
  - Caddy serves HTTPS on ports 80 and 443. Port 8000 stays on 127.0.0.1.
  - Postgres, Redis, and Ollama have no published ports.
  - The database password is random and generated on this computer.
  - No browser origins are allowed.
  - Rate limits apply to sign-in attempts, searches, and paid AI requests.
  - API keys are saved in .env.server on this computer, with the permissions of its folder.
```

On macOS and Linux, the last line says that only your account can read the file. Remove `--dry-run` to install. The [server installer reference](../../installers/server/README.md#flags) lists every flag.

## Update or change settings

To update a Git checkout, run `git pull --ff-only` in the project folder, then run the installer again. To change a setting, run the installer again.

- **Enter all your settings again**, including the API key. The wizard does not fill in your earlier answers.
- Step 1 shows a **Note** for the earlier installation, and for the port if the server is running. Both are expected.
- The installer keeps the database, its password, and any other settings you added to `.env.server`.
- You get a **new operator token**, and the old one stops working. You also get another invite code.

## Troubleshooting

If a step fails, the page shows which one. Read the last lines of the log, fix the cause, and choose **Try again**. **Change settings** takes you back to step 2. In this example, the computer had no internet connection during the model download.

![A stopped installation. Download the nomic-embed-text model shows Failed, and the log ends with a network error: no such host. Try again and Change settings buttons are below.](images/server/step-5-stopped.png)

| Problem | What to do |
| --- | --- |
| The installer says it needs Python 3.11 or newer | Install it as the message describes, then open a new terminal. |
| The page asks for a launch code | Copy the code, or the whole address, from the terminal. |
| Docker did not respond | Start Docker Desktop and wait until it is running. On Linux, run `sudo systemctl start docker`. |
| The port is in use | Choose another port in step 2, or stop the program that uses it. |
| A database exists, but the file with its password does not | Restore the old `.env.server`. The message also says how to erase the old data. |
| Automatic HTTPS needs ports 80 and 443 | Stop the program that uses them, then try again. |
| A web client cannot connect | Run the installer again and add the client's exact address in step 2. |
| You lost the operator token | Run the installer again to get a new one. |

The reference has [more fixes](../../installers/server/README.md#troubleshooting), and commands to [view logs, stop the server, and back it up](../../installers/server/README.md#manage-the-server).

## Next steps

1. [Install a client](client-installer.md) on each computer that needs one.
2. [Connect it to your server](connecting-server-and-client.md) with the connection link, or with the server URL and an invite code.
