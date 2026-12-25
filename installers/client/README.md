# baskr client installers

These scripts build a baskr client from this checkout. The client connects to a baskr server that you or your lab already runs. To set up a server, see the [main README](../../README.md).

| Client | Windows | macOS and Linux | Node.js |
| --- | --- | --- | --- |
| Desktop | `installers\client\install-client.cmd` | `bash installers/client/install-client.sh` | 22.12 or newer |
| Web | `installers\client\install-web-client.cmd` | `bash installers/client/install-web-client.sh` | 20.19 or newer in the 20 series, or 22.12 or newer |

Add `-DryRun` on Windows, or `--dry-run` on macOS and Linux, to check the requirements and print the steps without running them.

## Desktop client

The script installs the dependencies, builds the client, and starts it. The first start also downloads Electron.

To build an installer for your system instead, use `-BuildInstaller` or `--build-installer`. The files appear in `client/desktop/release`:

| System | Files |
| --- | --- |
| Windows | `baskr-Client-Setup-<version>.exe` and `baskr-Client-Portable-<version>.exe` |
| macOS | `.dmg` and `.zip` |
| Linux | `.AppImage` and `.deb` |

The `release-installers` workflow builds the same files for every `v*` tag and stores them as workflow artifacts.

**Unsigned builds.** The installers are not signed with a publisher certificate yet, so Windows SmartScreen and macOS Gatekeeper warn before the first start. Only continue if you built the file yourself or trust where it came from.

**Connection links.** Links such as `baskr://connect?server=...` open the installed client. The Windows portable build does not register them, because it runs from a temporary folder. Enter the server address by hand there.

**Tokens.** The client encrypts workspace tokens with the system keychain: DPAPI on Windows, Keychain on macOS, and GNOME Keyring or KWallet on Linux. Without a keychain, it keeps tokens in memory, and you sign in again after each restart.

**Linux sandbox.** Ubuntu 24.04 and newer restrict the sandbox that Electron relies on. If the client stops with a sandbox error, build and install the `.deb` package, which includes the AppArmor profile it needs.

## Web client

The script builds the client, serves it at `http://127.0.0.1:4173`, and opens your browser. Only your own computer can reach that address. Press Ctrl+C to stop it.

| Purpose | Windows | macOS and Linux |
| --- | --- | --- |
| Offer a server to connect to | `-Server https://baskr.example.org` | `--server https://baskr.example.org` |
| Use another port | `-Port 4180` | `--port 4180` |
| Leave the browser closed | `-NoOpen` | `--no-open` |

The browser calls the server directly, so the server must list the client's address in `CORS_ALLOWED_ORIGINS`, for example `http://127.0.0.1:4173`. The desktop client does not need this.

Once the client is built, you can also run the file server by itself: `node installers/client/serve-web-client.mjs --server https://baskr.example.org --port 4173 --open`. Use `--dist <dir>` to serve a build from another folder.
