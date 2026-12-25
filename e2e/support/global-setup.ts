import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import { cleanEnv, python, ROOT } from "./process";

/** Finds the stores, or starts throwaway ones, and hands their addresses to the tests. */
export default async function globalSetup(): Promise<(() => Promise<void>) | void> {
  if (!existsSync(path.join(ROOT, "frontend/user-platform/dist/index.html")))
    throw new Error("The web client is not built: run `npm ci && npm run build` in frontend/user-platform.");

  const { E2E_DATABASE_URL, E2E_REDIS_URLS, E2E_PG_BIN } = process.env;
  if (E2E_DATABASE_URL && E2E_REDIS_URLS) {
    if (E2E_REDIS_URLS.split(",").length !== 2)
      throw new Error("E2E_REDIS_URLS needs two addresses, separated by a comma: one for each test server.");
    console.log("Stores: PostgreSQL and Redis Stack from E2E_DATABASE_URL and E2E_REDIS_URLS.");
    return;
  }
  if (!E2E_PG_BIN) throw new Error(
    "Set E2E_DATABASE_URL and E2E_REDIS_URLS to throwaway services, or E2E_PG_BIN to a folder with initdb and pg_ctl. See e2e/README.md.");

  const child = spawn(python(), [path.join(__dirname, "local_stores.py"), E2E_PG_BIN],
    { env: cleanEnv(), stdio: ["pipe", "pipe", "inherit"], windowsHide: true });
  const exited = new Promise<void>(resolve => child.once("exit", () => resolve()));
  const line = await Promise.race([
    new Promise<string>(resolve => createInterface(child.stdout).once("line", resolve)),
    exited.then(() => { throw new Error("The local stores did not start."); }),
  ]);
  const stores = JSON.parse(line) as { database: string; redis: string[] };
  process.env.E2E_DATABASE_URL = stores.database;
  process.env.E2E_REDIS_URLS = stores.redis.join(",");
  console.log("Stores: a temporary PostgreSQL cluster and the Redis SUBSTITUTE. This run does not test Redis Stack.");
  return async () => {
    child.stdin.end();
    await exited;
  };
}
