# baskr

**baskr watches new research papers and tells you which ones matter to your work, and why.**

You write down your research questions, assumptions, and notes. baskr checks PubMed, arXiv, bioRxiv, medRxiv, and OpenAlex for new papers, compares each one with what you wrote, and puts the relevant ones in your feed.

It is open source and you run it yourself: a server on a computer you control, and a desktop app or web browser to read the feed.

[Website](https://www.baskr.net) · [Setup guides](#setup-guides) · [Quick start](#quick-start) · [Changelog](CHANGELOG.md)

![The baskr feed in the desktop app, connected to a server](docs/guides/images/connect/connected-feed.png)

Every flagged paper shows the reason it was chosen and the note it matched. The papers in this picture are examples.

## Setup guides

Each guide shows every step with screenshots.

| Guide | Use it to |
| --- | --- |
| **1. [Install a server](docs/guides/server-installer.md)** | Set up the server with the five-step wizard |
| **2. [Install a client](docs/guides/client-installer.md)** | Set up the desktop app or the local web client |
| **3. [Connect them](docs/guides/connecting-server-and-client.md)** | Sign in, add more servers, and invite other people |

If someone already runs a server for you, start with guide 2.

## Quick start

### 1. Get the project

```sh
git clone https://github.com/will-hamlin/baskr-code.git baskr
cd baskr
```

You can also download it as a ZIP file from GitHub and extract it. Run the commands below in that folder.

### 2. Install the server

You need:

- Docker with Compose v2
- Python 3.11 or newer
- An Anthropic API key with credit

| System | Command |
| --- | --- |
| macOS or Linux | `bash installers/server/install-server.sh` |
| Windows | `.\installers\server\install-server.cmd` |

A setup wizard opens in your browser. At the end it gives you an operator token, an invite code, and a `baskr://connect` link. Save the token: it cannot be shown again.

No browser on that machine? Add `--cli` to answer the same questions in the terminal.

### 3. Install a client

You need Node.js 22.12 or newer.

| Client | macOS or Linux | Windows |
| --- | --- | --- |
| Desktop app | `bash installers/client/install-client.sh` | `.\installers\client\install-client.cmd` |
| Local web client | `bash installers/client/install-web-client.sh` | `.\installers\client\install-web-client.cmd` |

There are no ready-made downloads yet, so these commands build the client on your computer.

### 4. Connect

1. Open the client and enter the server's address, or paste the `baskr://connect` link.
2. Redeem your invite code, or paste an access token.
3. Save the access token you receive. The server cannot recover it.

A web client also needs its own address listed in the server's `CORS_ALLOWED_ORIGINS` setting. The desktop app does not.

### Only for you, on one computer?

This starts the server and its web page together at http://127.0.0.1:5173, without sign-in. Only that computer can open it. You need Docker Engine 28 or newer with Compose v2, and an Anthropic API key.

| System | Command |
| --- | --- |
| macOS or Linux | `bash setup.sh` |
| Windows | `.\setup.cmd` |

The [installation reference](docs/install.md) covers updates, backups, and troubleshooting.

## How it works

1. You add research questions or notes to your workspace.
2. The server collects new papers and removes duplicates.
3. It compares each paper with your notes to find possible matches.
4. Claude labels each match: **answers**, **extends**, **contradicts**, or **background**.
5. You read the paper with its reason, mark whether it was relevant, and save or export it.

One server is enough for a whole lab. Each person has a separate workspace, and a client can save several servers. The [architecture overview](docs/architecture.md) has the details.

## Where your data goes

Your notes and saved papers are stored in the database of the server you connect to. If you run the server, that data stays with you, except for what these services receive:

| Service | What it receives |
| --- | --- |
| Anthropic | Paper text, and the notes from your workspace, to label matches. It can also receive text from PDFs. |
| OpenAI | Paper text and your notes, only if you choose OpenAI for embeddings. The installers use local Ollama by default. |
| Paper sources | Your search criteria, and a contact email if you set one |
| Your mail server | Addresses and digest content, only if you turn on email digests |

You can export or delete a workspace from its settings.

## Status

Version 0.2.0 is an early version. Email delivery and restoring a production backup have not been tested for this version. If you build desktop installers, they are not signed, so Windows and macOS show a warning the first time you open them.

## More documentation

| For | Read |
| --- | --- |
| Running a server for other people | [Shared server guide](docs/operating-server.md) |
| All installer options | [Server](installers/server/README.md) · [Client](installers/client/README.md) |
| Settings | [Example settings file](backend/.env.example) |
| Contributing and local development | [Contributing guide](CONTRIBUTING.md) |
| Reporting a security problem | [Security policy](SECURITY.md) |

baskr is licensed under the [AGPL-3.0](LICENSE).
