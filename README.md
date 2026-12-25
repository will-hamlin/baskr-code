# baskr

baskr is an open-source server–client literature monitor. A baskr Server watches academic sources and flags papers that relate to your research questions, assumptions, and notes. You read its feed from the desktop app or any web browser.

**Illustrative flag** · **EXTENDS**  
Reason: The paper tests the same sampling method in winter, when the original study collected no observations.  
Matched context: “Does seasonal coverage change our estimate of species richness?”

Version 0.2.0, unreleased. [What changed](CHANGELOG.md)

## Server and clients

| Part | What it does | Where it runs |
| --- | --- | --- |
| **baskr Server** | Collects papers, compares them with each workspace's context, and stores the results. | Docker on Windows, macOS, or Linux: your computer, a lab machine, or a VPS |
| **Desktop app** | Shows the feed, and keeps access tokens encrypted with the system keychain. | Windows, macOS, and Linux |
| **Web client** | Shows the same feed in a browser. | A hosted page, or a local copy on your computer |

One server is enough for a whole lab. Each person has a separate workspace, and a client can save several servers. See the [architecture overview](docs/architecture.md).

## Get the project

Download and extract the project, or clone it with Git.

```sh
git clone https://github.com/will-hamlin/baskr-code.git baskr
cd baskr
```

Run the commands below in that folder.

## 1. Install a baskr Server

Skip this step if someone already runs a server for you. You need Docker with Compose v2, Python 3.11 or newer, and a funded Anthropic API key.

**macOS or Linux**

```sh
bash installers/server/install-server.sh
```

**Windows**

```powershell
.\installers\server\install-server.cmd
```

This opens a five-step Setup Wizard in your browser. It finishes with an operator token, a single-use invite code, and a `baskr://connect` link. On a machine without a browser, add `--cli` to answer the same questions in the terminal, or `--non-interactive` to use flags and environment variables.

[Server installer guide, with screenshots](docs/guides/server-installer.md) · [All server options](installers/server/README.md)

## 2. Install a client

The desktop app needs Node.js 22.12 or newer to build.

| Client | macOS or Linux | Windows |
| --- | --- | --- |
| Desktop app | `bash installers/client/install-client.sh` | `.\installers\client\install-client.cmd` |
| Local web client | `bash installers/client/install-web-client.sh` | `.\installers\client\install-web-client.cmd` |

The `release-installers` workflow also builds `.exe`, `.dmg`, `.AppImage`, and `.deb` files for every version tag and stores them as workflow artifacts. They are not signed yet, so Windows and macOS warn before the first start.

[Client installer guide, with screenshots](docs/guides/client-installer.md) · [All client options](installers/client/README.md)

## 3. Connect

Open the `baskr://connect` link in the installed desktop app, or enter the server address on the connect screen. Then redeem an invite code or paste an access token. Save the token you receive: the server stores only its hash, so it cannot be recovered.

A web client can connect only if the server lists its address in `CORS_ALLOWED_ORIGINS`. The desktop app does not need this.

[Connecting server and client, with screenshots](docs/guides/connecting-server-and-client.md)

## Run everything on one computer

For a single-user setup without sign-in, `setup.sh` and `setup.cmd` still start the server and its web page together at http://127.0.0.1:5173. You need Docker Engine 28.0.0 or newer with Compose v2, and an Anthropic API key.

```sh
bash setup.sh      # macOS or Linux
```

```powershell
.\setup.cmd        # Windows
```

Only that computer can open it. See the [installation guide](docs/install.md) for updates, backups, and troubleshooting.

## How it works

1. Add a research question or a note to your workspace.
2. The server polls PubMed, arXiv, bioRxiv, medRxiv, and OpenAlex, and removes duplicate papers.
3. It compares each paper's embedding with workspace context to find candidate matches.
4. Claude classifies each candidate as answers, extends, contradicts, or background. Workspace settings determine which labels reach the feed.
5. Read the reason and matched context, record relevance, or save papers for export.

## Where your data goes

Clients send workspace context, uploads, and actions to the server you connect to, which stores them in its PostgreSQL database. If you run the server, that database and the API keys are yours.

- **Anthropic** receives candidate paper text and workspace context for classification. Claude can also process extracted PDF text.
- **Embeddings** run on the server with local Ollama by default. If the operator chooses OpenAI, paper text and workspace context are sent to OpenAI. The backend on its own, without an installer, defaults to OpenAI.
- **Academic sources** receive the configured search criteria, and the contact email if one is set.
- **A mail relay** receives the recipient address and digest content if you enable email digests.

On a server with sign-in, workspaces must acknowledge the research-data disclosure before submitting research. Workspace settings offer a ZIP export and deletion by exact workspace name, and saved papers export as CSL-JSON or Markdown. See the [operator guide](docs/operating-server.md) for retention details.

## Configuration and status

See the [backend environment example](backend/.env.example), [backend settings](backend/app/config.py), [server stack](compose.server.yml), [single-computer stack](compose.yml), and [shared-server guide](docs/operating-server.md).

This is an early, unreleased version. Live mail delivery and recovery from a production backup have not been verified for this release.

[Changelog](CHANGELOG.md) · [Contributing and DCO sign-off](CONTRIBUTING.md) · [Security reporting](SECURITY.md) · [AGPL-3.0 licence](LICENSE)

## Local backend dependencies

From `backend/`, run `pip install -r requirements.txt` for local development on Windows or macOS. Docker and Linux CI install the hash-checked `requirements.lock`.
