# Install a baskr client

A client shows you the papers that a baskr server has flagged. This guide installs one of the two clients on your computer:

| Client | Choose it if |
| --- | --- |
| [Desktop app](#desktop-app) | You want `baskr://connect` links to open baskr, and tokens encrypted by your system. It connects to any server you can reach. |
| [Local web client](#local-web-client) | You prefer your browser. The server's operator has to allow the client's address first. |

You also need a server to connect to. To run your own, see the [server installer guide](server-installer.md). The screenshots come from the real apps on Windows, connected to a demo server with made-up data.

## Before you start

1. Install [Node.js](https://nodejs.org). The desktop app needs 22.12 or newer. The web client also accepts 20.19 or newer in the 20 series. Check yours with `node --version`.
2. Download and extract the project, or clone it with Git.
3. Open a terminal in the project folder. On Windows, use PowerShell or Command Prompt.

To check the requirements and see the steps without running them, add `-DryRun` to any script below on Windows, or `--dry-run` on macOS and Linux.

## Desktop app

You can start the app from the project folder, or build an installer.

| | Start it from the folder | Build an installer |
| --- | --- | --- |
| Good for | Trying baskr | Everyday use |
| App menu entry | No | Yes, except for the portable `.exe` and the `.AppImage` |
| Opens `baskr://connect` links | No. Paste them into the app. | Yes, except for the portable `.exe`. With the `.AppImage`, it depends on your desktop. |

### Start it from the folder

**Windows**

```powershell
.\installers\client\install-client.cmd
```

**macOS or Linux**

```bash
bash installers/client/install-client.sh
```

The script installs the dependencies, builds the app, and starts it. The first start also downloads Electron. Run the same command to start baskr again.

### Build an installer

**Windows**

```powershell
.\installers\client\install-client.cmd -BuildInstaller
```

**macOS or Linux**

```bash
bash installers/client/install-client.sh --build-installer
```

The files appear in `client/desktop/release`. Each system builds its own files:

| System | File | How to install it |
| --- | --- | --- |
| Windows | `baskr-Client-Setup-<version>.exe` | Run it and follow [the setup pages](#windows-setup-pages). |
| Windows | `baskr-Client-Portable-<version>.exe` | Nothing to install. Run it from any folder. |
| macOS | `baskr-Client-<version>-<arch>.dmg` | Open it and drag baskr to Applications. |
| macOS | `baskr-Client-<version>-<arch>.zip` | Extract it and move baskr to Applications. |
| Linux | `baskr-Client-<version>-<arch>.deb` | `sudo apt install ./client/desktop/release/<file>.deb` |
| Linux | `baskr-Client-<version>-<arch>.AppImage` | Make it executable with `chmod +x`, then run it. |

The project's `release-installers` workflow builds the same files for each version tag and keeps them as workflow artifacts on GitHub.

### Warnings about unsigned files

The installers are not signed with a publisher certificate yet, so your system may warn you, mainly about files you downloaded. Continue only if you built the file yourself or trust where it came from.

- **Windows** shows "Windows protected your PC". Select **More info**, then **Run anyway**.
- **macOS** says that it cannot verify the app. Close the message, open **System Settings > Privacy & Security**, and select **Open Anyway** next to baskr.
- **Linux** shows no such warning.

### Windows setup pages

1. **Choose Installation Options.** Select **Only for me** to install without administrator rights, or **Anyone who uses this computer** to install for every account. Then select **Next**.
2. **Choose Install Location.** Keep the suggested folder or choose another, then select **Install**.

   ![Setup page "Choose Install Location" with the destination folder C:\Apps\baskr, the space required, and the buttons Back, Install, and Cancel](images/client/windows-installer-folder.png)

3. **Completing baskr Setup.** Leave **Run baskr** selected and select **Finish**. Windows opens `baskr://connect` links in the app after it has started once.

   ![Last setup page, "Completing baskr Setup", with "Run baskr" selected and the Finish button](images/client/windows-installer-finish.png)

Setup adds baskr to the Start menu and the desktop.

### First start

The app opens on the connect screen, which looks the same on every system. Continue with [Connect a client to a server](connecting-server-and-client.md).

![Desktop app on first start: the "Open your workspace" screen with a field for the server URL or connection link, a Test connection button, and a field for the access token](images/client/desktop-first-start.png)

### Linux differences

- **Sandbox.** Ubuntu 24.04 and newer restrict the sandbox that Electron relies on. If the app stops with a sandbox error, install the `.deb` file, which includes the AppArmor profile it needs.
- **Keyring.** The app needs GNOME Keyring or KWallet to save tokens. Without one, you sign in again after each restart.

## Local web client

**Windows**

```powershell
.\installers\client\install-web-client.cmd -Server https://baskr.example.org
```

**macOS or Linux**

```bash
bash installers/client/install-web-client.sh --server https://baskr.example.org
```

Replace the example address with your server's. The script installs the dependencies, builds the client, serves it at `http://127.0.0.1:4173`, and opens your browser. Only your own computer can reach that address. Keep the terminal open while you use baskr, and press Ctrl+C to stop.

| Purpose | Windows | macOS and Linux |
| --- | --- | --- |
| Fill in the server address | `-Server <address>` | `--server <address>` |
| Use another port | `-Port 4180` | `--port 4180` |
| Leave the browser closed | `-NoOpen` | `--no-open` |

With a server address, the client opens on the connect screen with the address filled in. Here, **Test connection** has already been selected:

![Web client connect screen: the server address http://127.0.0.1:8000, and the test result for the server Example Lab with the health value Healthy](images/client/web-client-connect.png)

The local web client only serves the page, so there is no baskr server at its own address. Always enter the address of your server.

Without a server address, the client opens on the baskr start page. Select **Connect to a server**.

![Web client start page with the links "Get baskr on GitHub", "See how to set it up", and "Connect to a server"](images/client/web-client-start.png)

**Allow the client's address on the server.** The operator has to add `http://127.0.0.1:4173`, or the port you chose, to `CORS_ALLOWED_ORIGINS`. See [what a browser needs](connecting-server-and-client.md#what-a-browser-needs).

## Update or remove

**Update.** Get the new version of the project, then run the same command again. For an installed app, build and run the new installer. Your servers and sign-ins stay.

**Remove the desktop app.** Removing the app does not delete its server list or saved sign-ins. To delete them too, first remove each server with **×** on the connect screen, or delete the data folder afterwards:

| System | Remove the app | Data folder |
| --- | --- | --- |
| Windows | **Settings > Apps > Installed apps** | `%APPDATA%\baskr` |
| macOS | Move baskr from Applications to the Trash | `~/Library/Application Support/baskr` |
| Linux | `sudo apt remove baskr-desktop`, or delete the `.AppImage` | `~/.config/baskr` |

**Remove the web client.** Stop it with Ctrl+C. Log out of each server first if you chose to stay signed in, then delete the project folder.

Your workspace and papers are on the server, so removing a client does not delete them.

## Troubleshooting

| Message or problem | What to do |
| --- | --- |
| "Install Node.js 22.12 or newer" | Install Node.js, then open a new terminal so that it finds `node`. |
| "Node.js … is too old" or "is not supported" | Install a current version of Node.js. |
| "Missing installer input" | The project folder is incomplete. Download or clone it again. |
| "The client files are missing" in the app window | Run the client script again instead of starting Electron yourself. |
| "Port 4173 is in use" | Close the other program, or choose another port. The server must allow the new address too. |
| "The server must be an HTTP or HTTPS address…" or "must not contain a path" | Pass only the address, such as `https://baskr.example.org`. |
| "Could not open a browser" | Open the address that the terminal printed. |
| A `baskr://connect` link does nothing | Start the installed app once, then try again. Or paste the link into the **Server URL or connection link** field. |

For all options, see the [client installer reference](../../installers/client/README.md).
