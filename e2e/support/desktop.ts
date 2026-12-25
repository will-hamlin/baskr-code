import { _electron, type ElectronApplication, type Page } from "@playwright/test";
import type { ChildProcess } from "node:child_process";
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { ROOT } from "./process";
import { test as base } from "./fixtures";

const DESKTOP = path.join(ROOT, "client/desktop");

/** Electron as installed for the desktop client. Its package downloads it on first use. */
export function electronPath(): string {
  if (!existsSync(path.join(DESKTOP, "dist/main.js")))
    throw new Error("client/desktop/dist is missing: run `npm ci && npm run build` in client/desktop.");
  return require(path.join(DESKTOP, "node_modules/electron")) as string;
}

function environment(extra: Record<string, string>): Record<string, string> {
  const env = { ...process.env, ...extra } as Record<string, string>;
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.BASKR_CLIENT_DIST;
  return env;
}

// Linux test machines have no keyring. Naming the fallback makes that certain,
// so the client must keep tokens in memory there.
const PLATFORM_ARGS = process.platform === "linux" ? ["--password-store=basic"] : [];

export const electronArgs = (userData: string, ...args: string[]) => [
  ...PLATFORM_ARGS, `--user-data-dir=${userData}`, DESKTOP, ...args,
];

declare global {
  // Set in Electron's main process by the tests.
  var e2eOpened: string[];
  var e2eSent: { url: string; authorization: string }[];
}

export class DesktopClient {
  private readonly child: ChildProcess;

  private constructor(readonly app: ElectronApplication, readonly page: Page) {
    this.child = app.process();
  }

  /** `locked` keeps the single-instance lock that installed clients use. */
  static async launch(userData: string, { args = [], locked = false }: { args?: string[]; locked?: boolean } = {}): Promise<DesktopClient> {
    const app = await _electron.launch({
      executablePath: electronPath(),
      // Playwright turns the sandbox off unless told otherwise. People run with it on.
      chromiumSandbox: true,
      args: electronArgs(userData, ...args),
      env: environment(locked ? {} : { BASKR_TEST_USER_DATA: userData }),
    });
    // No test may open the real browser of the person who runs it.
    await app.evaluate(({ shell }) => {
      globalThis.e2eOpened = [];
      shell.openExternal = async (url: string) => { globalThis.e2eOpened.push(url); };
      globalThis.e2eSent = [];
      const send = globalThis.fetch;
      globalThis.fetch = (input, init) => {
        globalThis.e2eSent.push({ url: String(input), authorization: new Headers(init?.headers).get("authorization") ?? "" });
        return send(input, init);
      };
    });
    return new DesktopClient(app, await app.firstWindow());
  }

  /** Links that the client handed to the system browser. */
  opened(): Promise<string[]> { return this.app.evaluate(() => globalThis.e2eOpened); }

  /** Requests that the main process sent. */
  sent(): Promise<{ url: string; authorization: string }[]> { return this.app.evaluate(() => globalThis.e2eSent); }

  /** Whether this computer can encrypt tokens, by the rule that the client uses. */
  hasKeychain(): Promise<boolean> {
    return this.app.evaluate(({ safeStorage }) => safeStorage.isEncryptionAvailable() &&
      !(process.platform === "linux" && safeStorage.getSelectedStorageBackend() === "basic_text"));
  }

  /** Quits the client, or ends it if it no longer responds. */
  async close(): Promise<void> {
    const forced = setTimeout(() => this.child.kill("SIGKILL"), 10_000);
    await this.app.close().catch(() => {});
    clearTimeout(forced);
  }
}

/** The names of all files under a folder that contain the text. */
export function filesContaining(folder: string, text: string): string[] {
  const needles = [Buffer.from(text, "utf8"), Buffer.from(text, "utf16le"), Buffer.from(Buffer.from(text).toString("base64").replace(/=+$/, ""))];
  return readdirSync(folder, { recursive: true, withFileTypes: true })
    .filter(entry => entry.isFile())
    .map(entry => path.join(entry.parentPath, entry.name))
    .filter(file => {
      const content = readFileSync(file);
      return needles.some(needle => content.includes(needle));
    });
}

interface DesktopFixtures {
  userData: string;
  /** Starts the client on this test's profile. It is closed after the test. */
  launch: (options?: Parameters<typeof DesktopClient.launch>[1]) => Promise<DesktopClient>;
}

export const test = base.extend<DesktopFixtures>({
  userData: async ({}, use) => {
    const folder = mkdtempSync(path.join(os.tmpdir(), "baskr-e2e-client-"));
    await use(folder);
    // Windows can hold files for a moment after the program ends.
    rmSync(folder, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
  },
  launch: async ({ userData }, use, testInfo) => {
    const clients: DesktopClient[] = [];
    await use(async options => {
      const client = await DesktopClient.launch(userData, options);
      clients.push(client);
      return client;
    });
    if (testInfo.status !== testInfo.expectedStatus) {
      const page = clients.at(-1)?.page;
      const body = await page?.screenshot({ timeout: 5_000 }).catch(() => undefined);
      if (body) await testInfo.attach("window", { body, contentType: "image/png" });
    }
    await Promise.all(clients.map(client => client.close()));
  },
});
