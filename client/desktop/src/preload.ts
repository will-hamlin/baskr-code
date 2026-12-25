// Runs sandboxed: only type imports are allowed besides "electron".
import { contextBridge, ipcRenderer } from "electron";
import type { BaskrDesktopBridge } from "./types";

const VERSION_FLAG = "--baskr-app-version=";

const listeners = new Set<(uri: string) => void>();
let undelivered: string[] = [];

function deliver(): void {
  if (!listeners.size) return;
  const uris = undelivered;
  undelivered = [];
  for (const uri of uris) for (const listener of [...listeners]) listener(uri);
}

ipcRenderer.on("baskr:connect-uri", (_event, uri: unknown) => {
  if (typeof uri !== "string") return;
  undelivered.push(uri);
  deliver();
});

const bridge: BaskrDesktopBridge = {
  isDesktop: true,
  platform: process.platform,
  appVersion: process.argv.find((arg) => arg.startsWith(VERSION_FLAG))?.slice(VERSION_FLAG.length) ?? "",
  apiRequest: (req) => ipcRenderer.invoke("baskr:api-request", req),
  cancelRequest: (requestId) => ipcRenderer.invoke("baskr:cancel-request", requestId),
  getState: () => ipcRenderer.invoke("baskr:get-state"),
  saveState: (state) => ipcRenderer.invoke("baskr:save-state", state),
  getToken: (serverId, expectedOrigin) => ipcRenderer.invoke("baskr:get-token", serverId, expectedOrigin),
  setToken: (serverId, token, serverOrigin) => ipcRenderer.invoke("baskr:set-token", serverId, token, serverOrigin),
  clearToken: (serverId) => ipcRenderer.invoke("baskr:clear-token", serverId),
  getPendingConnectUri: () => ipcRenderer.invoke("baskr:get-pending-connect-uri"),
  onConnectUri: (cb) => {
    // A wrapper keeps two subscriptions of the same callback independent.
    const listener = (uri: string) => cb(uri);
    listeners.add(listener);
    queueMicrotask(deliver);
    return () => {
      listeners.delete(listener);
    };
  },
  openExternal: (url) => ipcRenderer.invoke("baskr:open-external", url),
};

contextBridge.exposeInMainWorld("baskrDesktop", bridge);
