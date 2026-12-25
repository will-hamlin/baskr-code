# Connect a client to a server

This guide takes you from an installed client to your paper feed. You need:

- a client: the desktop app or a web client. See [Install a baskr client](client-installer.md).
- from the person who runs the server, one of these:
  - a **connection link** that starts with `baskr://connect`
  - the **server address** and an **invite code**
  - the **server address** and an **access token**

If you run the server yourself, the installer gave you an operator token, an invite code, and a connection link. See the [server installer guide](server-installer.md).

The screenshots come from the real apps, connected to a demo server on the same computer. Its address is `http://127.0.0.1:8000`, and all names, codes, and tokens are made up. Yours will differ.

## 1. Enter the server

**With a connection link and the installed desktop app,** open the link. baskr opens with the server and the invite code filled in. The link sends nothing by itself, so check that the server is the one you expect.

![Connect screen opened from a connection link: "Create your workspace", with the server address and the invite code filled in and the workspace name empty](images/connect/open-connection-link.png)

**In a web client, the portable app, or an app started from the project folder,** paste the whole link into **Server URL or connection link**. The client splits it into the server address and the invite code.

**Without a link,** enter the address yourself. Include `https://` or `http://`, and the port if there is one. Leave out any path.

![Connect screen with the server address http://127.0.0.1:8000 entered and the Test connection button below it](images/connect/connect-screen.png)

If you see "Unencrypted HTTP sends tokens in plain text", others on the network could read your token. Continue only on a network you trust, or over a VPN such as Tailscale.

## 2. Test the connection

Select **Test connection**. If it works, the client shows the server's name, version, AI providers, and health.

![Successful test: a card with the server name Example Lab, version 0.2.0, embeddings by ollama, classification by anthropic with claude-haiku-4-5, and the health value Healthy](images/connect/test-connection-succeeded.png)

"Degraded" or "Down" means that the server answered but has a problem. The parts that fail are listed below. Tell the operator.

If the client cannot reach the server, it says so:

![Failed test of http://192.0.2.10:8000: a warning about unencrypted HTTP, and the message "Could not reach that server. Check the address, and that the server is running."](images/connect/test-connection-unreachable.png)

A web client shows the same message when the browser blocks the connection, because the browser does not tell the page why:

![Web client with a correct server address and the message "Could not reach that server", because the server does not allow this client's address](images/connect/test-connection-cors-blocked.png)

To tell the two apart, open the server address followed by `/api/health` in the same browser, such as `http://127.0.0.1:8000/api/health`. If you see text with `"service":"baskr"`, the server is running and the browser is blocking the client. Continue with the next section.

### What a browser needs

A web client works only if both of these are true. The desktop app needs neither, because it does not send its requests through a browser page.

1. **The server allows the client's address.** The operator adds it to `CORS_ALLOWED_ORIGINS`: scheme, host, and port, without a path or wildcard. It must match the address bar exactly. `http://127.0.0.1:4173` and `http://localhost:4173` are different addresses.
2. **The server uses HTTPS if the client does.** Browsers block plain HTTP requests from an HTTPS page, except to the same computer in some browsers. The local web client uses `http://127.0.0.1:4173`, so it can reach both kinds of server.

To change the allowed addresses, the operator runs the server installer again with the same settings and the full list of web client addresses. The Setup Wizard asks for them, and the command line has `--cors-allowed-origins`. This also replaces the operator token, so save the new one.

## 3. Sign in

### With an invite

An invite creates a new, empty workspace.

1. If the invite form is not open yet, select **Have an invite code?**
2. Check the **Invite code**, and enter a **Workspace name**, such as the name of your lab.
3. Choose whether to stay signed in. See [Where your token is stored](#where-your-token-is-stored).
4. Select **Redeem invite**.

![Invite form with the invite code filled in, the workspace name Kelp Forest Lab, and the Redeem invite button](images/connect/redeem-invite.png)

5. Copy the access token and keep it in a safe place, such as a password manager. The server stores only a hash of it, so nobody can show it to you again. You need it to sign in on another device or after you log out.
6. Select **I have saved it**.

![The "Save your access token" step: a placeholder token, the Copy token button, and the I have saved it button](images/connect/save-access-token.png)

The new workspace opens and asks for your research question. baskr compares new papers with it.

![New workspace with the question "What question are you researching?", a text field, and a button to upload a PDF, RIS, or CSL-JSON file](images/connect/new-workspace.png)

### With an access token

Use this for a workspace that already exists, or to sign in as the operator.

1. If the invite form is open, select **Use an access token**.
2. Paste the token. It stays hidden.
3. Choose whether to stay signed in, and select **Continue**.

![Connect screen with a tested server, a hidden access token in the token field, and the Continue button](images/connect/paste-access-token.png)

Everyone who signs in with the same token shares one workspace.

### On a server without sign-in

A server for one person on one computer can run without sign-in. After a successful test, select **Open local workspace**.

## 4. You are connected

The feed shows the papers flagged for your workspace, and why each one matters to you.

![Connected feed "Flagged publications" with made-up papers, each with a label, a reason, the matched research question, and a relevance score](images/connect/connected-feed.png)

## Use more than one server

Open the account menu at the top right. It shows the server you are connected to. Select **Switch server**.

![Account menu with the workspace Reef Ecology Group, the server Example Lab at 127.0.0.1:8000, and the Switch server link](images/connect/switch-server-menu.png)

The connect screen lists your saved servers. A server is saved after your first successful sign-in.

![Connect screen with the saved servers Example Lab and Field Station, the Use saved sign-in button, and the link Back to Coastal Survey Team](images/connect/saved-servers.png)

- **Return to a saved server:** select its name, then **Use saved sign-in**.
- **Add a server:** enter its address or connection link, and sign in.
- **Remove a server:** select **×** next to its name. This also deletes its saved sign-in from this device.
- **Stay where you are:** select **Back to** your workspace. Opening this screen does not sign you out.

Each token belongs to one server. If you choose another server, the client clears the token and invite code you typed.

## Invite other people

Only the operator can do this.

1. Sign in with the operator token.
2. Open the account menu and select **Team & access**.
3. Enter a note that helps you recognize the invite. Choose when it expires, from 1 to 365 days, and how many workspaces it can create, from 1 to 100.
4. Select **Create invite**.

![Team & access page with the invite form: the note Kelp Forest Lab, 7 days until it expires, 1 use, and the Create invite button above a list with one active invite](images/connect/create-invite.png)

5. Copy the connection link or the code now. The page does not show them again. Send them privately, because anyone who has an unused invite can create a workspace.

![New invite with a placeholder code and connection link, a note that the link uses a local address and only works on the server's computer, and the invite list](images/connect/invite-created.png)

If the page says that the link uses a local address, it works only on the computer that runs the server. To invite people on other computers, the operator has to install the server with an address they can reach.

**Revoke an invite** by selecting **Revoke** in the list. Nobody can redeem it any more. Workspaces that were already created with it keep working.

![Invite list after revoking: Reading group is Active with a Revoke link, and Kelp Forest Lab is Revoked](images/connect/invite-revoked.png)

## Where your token is stored

| | "Keep me signed in" selected | Not selected |
| --- | --- | --- |
| Desktop app | Encrypted in the app's data folder with DPAPI on Windows, Keychain on macOS, or GNOME Keyring or KWallet on Linux. | In memory, until the app closes |
| Web client | In the browser's local storage for the client's address, **not encrypted** | In the browser tab, until it closes |

- The option is on by default in the desktop app and off in the browser.
- Do not select it on a shared computer. Anyone who uses your computer account or browser profile could open your workspace.
- Without a system keychain, the desktop app keeps tokens in memory only.
- **Log out** in the account menu deletes the saved token from this device. The token itself keeps working.

If someone else may have seen your token, open the account menu, then **Workspace usage and access**, and select **Rotate access token**. The old token stops working at once. Save the new one. Running the server installer again also replaces the operator token.

## Troubleshooting

| Message | Cause and fix |
| --- | --- |
| "Could not reach that server. Check the address, and that the server is running." | The address is wrong, the server is stopped, a firewall is in the way, or, in a web client, the browser blocks the connection. See [step 2](#2-test-the-connection). `127.0.0.1` always means your own computer, so use another address for a server elsewhere. |
| "That address did not respond like a baskr server." | Something else answers at that address. Check the port. In the local web client, also check that the address is not empty. |
| "Enter a baskr server URL." | The address is empty. Enter your server's address. |
| "Enter a full server address that starts with https:// or http://." | Add `https://` or `http://` in front of the address. |
| "Enter only the server address, without a path." | Remove everything after the host name and port. |
| "That connection link is not valid." | Copy the whole link again, starting with `baskr://connect?`. |
| "This invite cannot be redeemed." | The code is mistyped, expired, used up, or revoked. Ask for a new one. |
| "Too many attempts. Try again later." | The server accepts five invite attempts per minute from one address. Wait a minute. |
| "That access token was not accepted." | The token is incomplete, was replaced, or belongs to another server. |
| "That saved sign-in is no longer accepted. Enter an access token." | The token was replaced. Paste the new one. |
| "Cannot reach the baskr backend" when the client starts | Your last server does not answer. Select **Retry**, or **Connect to another server**. |
| You lost your access token | It cannot be recovered. If a client is still signed in, rotate the token there. Otherwise, ask the operator, who can issue a new token for your workspace. |

## More

- [Client installer reference](../../installers/client/README.md)
- [Server installer reference](../../installers/server/README.md)
- [How the server and clients work together](../architecture.md)
