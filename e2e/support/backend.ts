import { spawn, type ChildProcess } from "node:child_process";
import { createWriteStream, mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { cleanEnv, freePort, OUTPUT, python, ROOT, run, stopProcess } from "./process";
import { EMBEDDING_DIMS } from "./providers";

const BACKEND = path.join(ROOT, "backend");

export interface Workspace {
  id: string;
  name: string;
  token: string;
}

export interface Invite {
  id: number;
  code: string;
  connect_uri: string;
}

export interface BackendOptions {
  /** Lowercase letters. Names the database and the log file. */
  key: string;
  serverName: string;
  redisUrl: string;
  allowedOrigins: string[];
  providersUrl: string;
}

/** One baskr server: the real application in its own process, with a database
 * and a Redis of its own, as two separate installations would have. */
export class Backend {
  operator!: Workspace;
  private child: ChildProcess | null = null;
  /** An empty folder, so that a developer's backend/.env is never read. */
  private readonly cwd = mkdtempSync(path.join(os.tmpdir(), "baskr-e2e-server-"));
  private readonly logFile: string;

  private constructor(
    readonly options: BackendOptions,
    readonly port: number,
    private readonly databaseUrl: string,
  ) {
    mkdirSync(OUTPUT, { recursive: true });
    this.logFile = path.join(OUTPUT, `server-${options.key}.log`);
  }

  get url(): string { return `http://127.0.0.1:${this.port}`; }
  get host(): string { return `127.0.0.1:${this.port}`; }
  get name(): string { return this.options.serverName; }

  static async create(options: BackendOptions): Promise<Backend> {
    const admin = process.env.E2E_DATABASE_URL!;
    const name = `baskr_e2e_${options.key}`;
    await helper({ action: "recreate", admin, name });
    const url = new URL(admin);
    url.pathname = `/${name}`;
    const backend = new Backend(options, await freePort(), url.href);
    try {
      await backend.start();
      backend.operator = await backend.issueOperator();
    } catch (error) {
      await backend.dispose().catch(() => {});
      throw error;
    }
    return backend;
  }

  private env(extra: Record<string, string> = {}): Record<string, string> {
    return cleanEnv({
      PYTHONPATH: BACKEND,
      DATABASE_URL: this.databaseUrl,
      DATABASE_SSL: "disable",
      REDIS_URL: this.options.redisUrl,
      SERVER_NAME: this.name,
      PUBLIC_SERVER_URL: this.url,
      CORS_ALLOWED_ORIGINS: this.options.allowedOrigins.join(","),
      AUTH_DISABLED: "false",
      RATE_LIMIT_ENABLED: "false",
      SOURCES_ENABLED: "",
      BACKFILL_ENABLED: "false",
      AUTO_QUESTIONS_ENABLED: "false",
      EMBEDDING_PROVIDER: "ollama",
      EMBEDDING_MODEL: "nomic-embed-text",
      EMBEDDING_DIMS: String(EMBEDDING_DIMS),
      OLLAMA_URL: this.options.providersUrl,
      ANTHROPIC_API_KEY: "fake-e2e-key-never-valid",
      ANTHROPIC_BASE_URL: this.options.providersUrl,
      // Anything that still tries to leave this computer fails at once.
      HTTP_PROXY: "http://127.0.0.1:9",
      HTTPS_PROXY: "http://127.0.0.1:9",
      NO_PROXY: "127.0.0.1,localhost",
      ...extra,
    });
  }

  /** Starts the server on its own port and waits until every part is ready. */
  async start(extra: Record<string, string> = {}): Promise<void> {
    if (this.child) throw new Error(`${this.name} is already running.`);
    const child = spawn(python(), ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(this.port)],
      { cwd: this.cwd, env: this.env(extra), stdio: ["ignore", "pipe", "pipe"], windowsHide: true });
    const log = createWriteStream(this.logFile, { flags: "a" });
    child.stdout.pipe(log, { end: false });
    child.stderr.pipe(log, { end: false });
    this.child = child;
    let exited = false;
    child.once("exit", () => { exited = true; });
    const deadline = Date.now() + 60_000;
    for (;;) {
      if (exited) throw new Error(`${this.name} stopped during startup:\n${this.log().slice(-4000)}`);
      try {
        const health = await (await fetch(`${this.url}/api/health`)).json() as Record<string, string>;
        if (health.status === "ok" && health.scheduler === "running") return;
      } catch {
        /* Not listening yet. */
      }
      if (Date.now() > deadline) throw new Error(`${this.name} did not become ready:\n${this.log().slice(-4000)}`);
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  }

  async stop(): Promise<void> {
    const child = this.child;
    this.child = null;
    if (child) await stopProcess(child);
  }

  async restart(extra: Record<string, string> = {}): Promise<void> {
    await this.stop();
    await this.start(extra);
  }

  async dispose(): Promise<void> {
    await this.stop();
    // Windows can hold the folder for a moment after the server ends.
    rmSync(this.cwd, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
  }

  /** Everything the server has written to its log. */
  log(): string {
    return readFileSync(this.logFile, "utf8");
  }

  /** Calls the API without a browser, and so without CORS. */
  request(route: string, options: { token?: string; method?: string; json?: unknown; headers?: Record<string, string> } = {}): Promise<Response> {
    return fetch(this.url + route, {
      method: options.method ?? (options.json === undefined ? "GET" : "POST"),
      headers: {
        ...(options.token && { Authorization: `Bearer ${options.token}` }),
        ...(options.json !== undefined && { "Content-Type": "application/json" }),
        ...options.headers,
      },
      body: options.json === undefined ? undefined : JSON.stringify(options.json),
    });
  }

  private async call<T>(route: string, options: Parameters<Backend["request"]>[1]): Promise<T> {
    const response = await this.request(route, options);
    if (!response.ok) throw new Error(`${route} answered ${response.status}: ${await response.text()}`);
    return await response.json() as T;
  }

  /** The status that a credential gets from a protected route. */
  async statusOf(token: string): Promise<number> {
    return (await this.request("/api/auth/session", { token })).status;
  }

  private async issueOperator(): Promise<Workspace> {
    const name = `${this.name} operator`;
    // The command that operators use themselves.
    const output = await run(python(), ["-m", "scripts.issue_tenant_token", "--id", "operator", "--name", name, "--operator"],
      { cwd: this.cwd, env: this.env() });
    return { id: "operator", name, token: output.match(/^token\s*: (\S+)/m)![1] };
  }

  createInvite(options: { note?: string; max_uses?: number } = {}): Promise<Invite> {
    return this.call("/api/operator/invites", { token: this.operator.token, json: { expires_days: 7, ...options } });
  }

  /** Creates a workspace through the public invite flow. */
  async createWorkspace(name: string): Promise<Workspace> {
    const { code } = await this.createInvite({ note: name });
    const { token } = await this.call<{ token: string }>("/api/invites/redeem", { json: { code, workspace_name: name } });
    const { tenant } = await this.call<{ tenant: { id: string } }>("/api/auth/session", { token });
    return { id: tenant.id, name, token };
  }

  async addContext(workspace: Workspace, text: string): Promise<string> {
    await this.call("/api/workspace/disclosure", { token: workspace.token, method: "POST" });
    return (await this.call<{ id: string }>("/api/context/text", { token: workspace.token, json: { text, type: "question" } })).id;
  }

  /** Puts a paper in the workspace's feed through the server's own storage code. */
  flagPaper(workspace: Workspace, title: string): Promise<string> {
    return helper({ action: "flag", tenant: workspace.id, title }, this.env());
  }

  sql<Row = Record<string, unknown>>(sql: string, ...args: unknown[]): Promise<Row[]> {
    return helper({ action: "sql", url: this.databaseUrl, sql, args });
  }
}

async function helper<Result>(request: Record<string, unknown>, env = cleanEnv()): Promise<Result> {
  const output = await run(python(), [path.join(__dirname, "admin.py")], { env, input: JSON.stringify(request) });
  return JSON.parse(output) as Result;
}
