import { app, BrowserWindow, ipcMain, protocol, safeStorage, session, shell } from "electron";
import fs from "node:fs";
import path from "node:path";
import { abortAllRequests, cancelTrackedRequest, executeTrackedRequest } from "./proxy";
import { APP_ORIGIN, APP_SCHEME, createStaticHandler, isAppUrl } from "./static";
import { DesktopStore, type SafeStorageLike } from "./store";
import type { BaskrDesktopApiRequest, DesktopState } from "./types";
import { parseConnectUri, validateExternalUrl } from "./validation";

const testUserData = process.env.BASKR_TEST_USER_DATA;
const appVersion: string = JSON.parse(fs.readFileSync(path.join(__dirname, "../package.json"), "utf8")).version;

let mainWindow: BrowserWindow | null = null;
let pendingConnectUri: string | null = null;
/** Set once the page has asked for its pending link, so later ones go live. */
let rendererReady = false;
const inFlightRequests = new Map<string, AbortController>();

function distRoot(): string {
  if (process.env.BASKR_CLIENT_DIST) return path.resolve(process.env.BASKR_CLIENT_DIST);
  if (app.isPackaged) return path.join(process.resourcesPath, "web-dist");
  return path.resolve(__dirname, "../../../frontend/user-platform/dist");
}

const keychain: SafeStorageLike = {
  isEncryptionAvailable: () =>
    safeStorage.isEncryptionAvailable() &&
    // Without a keyring, Linux "encrypts" with a password built into Chromium.
    !(process.platform === "linux" && safeStorage.getSelectedStorageBackend() === "basic_text"),
  encryptString: (plainText) => safeStorage.encryptString(plainText),
  decryptString: (encrypted) => safeStorage.decryptString(encrypted),
};

/** Async, so that a refused address rejects. An error thrown from a window
 * handler would stop the client behind a system error dialog. */
async function openExternal(raw: string): Promise<void> {
  return shell.openExternal(validateExternalUrl(raw));
}

function openExternalIfValid(raw: string): void {
  openExternal(raw).catch(() => console.warn("Blocked or failed to open an external link."));
}

function receiveConnectUri(uri: string | undefined): void {
  if (!uri || !parseConnectUri(uri)) return;
  if (mainWindow && rendererReady) mainWindow.webContents.send("baskr:connect-uri", uri);
  else pendingConnectUri = uri;
}

function findConnectUri(argv: string[]): string | undefined {
  return argv.find((arg) => /^baskr:\/\//i.test(arg));
}

function focusWindow(): void {
  if (!mainWindow) {
    if (app.isReady()) createWindow();
    return;
  }
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function registerIpc(store: DesktopStore): void {
  const handle = <Args extends unknown[], Result>(channel: string, handler: (...args: Args) => Result) => {
    ipcMain.handle(channel, (event, ...args) => {
      if (!isAppUrl(event.senderFrame?.url)) throw new Error("Blocked a call from an untrusted page.");
      return handler(...(args as Args));
    });
  };
  handle("baskr:api-request", (req: BaskrDesktopApiRequest) => executeTrackedRequest(inFlightRequests, req));
  handle("baskr:cancel-request", (requestId: string) => cancelTrackedRequest(inFlightRequests, requestId));
  handle("baskr:get-state", () => store.getState());
  handle("baskr:save-state", (state: DesktopState) => store.saveState(state));
  handle("baskr:get-token", (serverId: string, expectedOrigin: string) => store.getToken(serverId, expectedOrigin));
  handle("baskr:set-token", (serverId: string, token: string, serverOrigin: string) =>
    store.setToken(serverId, token, serverOrigin));
  handle("baskr:clear-token", (serverId: string) => store.clearToken(serverId));
  handle("baskr:get-pending-connect-uri", () => {
    const uri = pendingConnectUri;
    pendingConnectUri = null;
    rendererReady = true;
    return uri;
  });
  handle("baskr:open-external", (url: string) => openExternal(url));
}

function createWindow(): void {
  rendererReady = false;
  const window = new BrowserWindow({
    width: 1280,
    height: 840,
    minWidth: 900,
    minHeight: 620,
    backgroundColor: "#faf9f6",
    title: "baskr",
    autoHideMenuBar: true,
    icon: path.join(__dirname, "../assets/icon.png"),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      additionalArguments: [`--baskr-app-version=${appVersion}`],
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      spellcheck: true,
    },
  });
  mainWindow = window;
  window.on("closed", () => {
    abortAllRequests(inFlightRequests);
    if (mainWindow === window) mainWindow = null;
  });

  const { webContents } = window;
  webContents.on("did-start-navigation", (details) => {
    if (details.isMainFrame && !details.isSameDocument) rendererReady = false;
  });
  webContents.on("will-navigate", (details) => {
    if (isAppUrl(details.url)) return;
    details.preventDefault();
    openExternalIfValid(details.url);
  });
  webContents.on("will-redirect", (details) => {
    if (!isAppUrl(details.url)) details.preventDefault();
  });
  webContents.on("will-attach-webview", (event) => event.preventDefault());
  webContents.setWindowOpenHandler(({ url }) => {
    openExternalIfValid(url);
    return { action: "deny" };
  });

  window.loadURL(`${APP_ORIGIN}/index.html`).catch((error: { code?: string }) => {
    // A reload during startup aborts the first load. That is not a failure.
    if (error.code !== "ERR_ABORTED") console.error("The client window failed to load.");
  });
}

function registerConnectProtocol(): void {
  // The portable build unpacks to a temporary folder, so a registration made
  // from it would point at a program that no longer exists.
  if (!app.isPackaged || testUserData || process.env.PORTABLE_EXECUTABLE_FILE) return;
  try {
    if (!app.setAsDefaultProtocolClient("baskr")) console.warn("Could not register baskr:// links.");
  } catch {
    console.warn("Could not register baskr:// links.");
  }
}

function start(): void {
  protocol.registerSchemesAsPrivileged([
    { scheme: APP_SCHEME, privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: false } },
  ]);
  if (process.platform === "win32") app.setAppUserModelId("org.baskr.client");

  receiveConnectUri(findConnectUri(process.argv));
  app.on("second-instance", (_event, argv) => {
    receiveConnectUri(findConnectUri(argv));
    focusWindow();
  });
  app.on("open-url", (event, url) => {
    event.preventDefault();
    receiveConnectUri(url);
    focusWindow();
  });
  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") app.quit();
  });
  app.on("activate", focusWindow);

  void app.whenReady().then(() => {
    // The client only ever copies text. Everything else stays denied.
    const allowed = (permission: string) => permission === "clipboard-sanitized-write";
    session.defaultSession.setPermissionRequestHandler((_contents, permission, callback) => callback(allowed(permission)));
    session.defaultSession.setPermissionCheckHandler((_contents, permission) => allowed(permission));

    protocol.handle(APP_SCHEME, createStaticHandler(distRoot()));
    registerIpc(new DesktopStore(app.getPath("userData"), keychain));
    registerConnectProtocol();
    createWindow();
  });
}

if (testUserData) {
  // Tests run several isolated instances at once, so they skip the lock.
  fs.mkdirSync(testUserData, { recursive: true });
  app.setPath("userData", path.resolve(testUserData));
  start();
} else if (app.requestSingleInstanceLock()) {
  start();
} else {
  app.quit();
}
