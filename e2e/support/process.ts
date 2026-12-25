import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import net from "node:net";
import path from "node:path";

export const ROOT = path.resolve(__dirname, "../..");
/** Traces and server logs. Two runs at the same time need a folder each. */
export const OUTPUT = path.resolve(__dirname, "..", process.env.E2E_OUTPUT ?? "test-results");

/** The Python that has the backend's dependencies installed. */
export function python(): string {
  if (process.env.E2E_PYTHON) return process.env.E2E_PYTHON;
  const venv = path.join(ROOT, "backend/.venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  return existsSync(venv) ? venv : "python";
}

const SYSTEM_VARIABLES = [
  "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "WINDIR", "TEMP", "TMP", "TMPDIR",
  "HOME", "USERPROFILE", "LANG", "LC_ALL", "LD_LIBRARY_PATH",
];

/** Only what a program needs to run. Real keys and database addresses in the
 * developer's shell must never reach a test server. */
export function cleanEnv(extra: Record<string, string> = {}): Record<string, string> {
  const env: Record<string, string> = { PYTHONDONTWRITEBYTECODE: "1", PYTHONUTF8: "1" };
  for (const [name, value] of Object.entries(process.env))
    if (value !== undefined && SYSTEM_VARIABLES.includes(name.toUpperCase())) env[name] = value;
  return { ...env, ...extra };
}

export function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.on("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address() as net.AddressInfo;
      probe.close(() => resolve(port));
    });
  });
}

/** Ends a child process and waits until it is gone. */
export async function stopProcess(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) return;
  const exited = new Promise<void>(resolve => child.once("exit", () => resolve()));
  child.kill("SIGTERM");
  const forced = setTimeout(() => child.kill("SIGKILL"), 10_000);
  await exited;
  clearTimeout(forced);
}

/** Runs a program to the end and returns its output. */
export function run(command: string, args: string[], options: {
  env: Record<string, string>; cwd?: string; input?: string;
}): Promise<string> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { cwd: options.cwd, env: options.env, windowsHide: true });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", chunk => { stdout += chunk; });
    child.stderr.on("data", chunk => { stderr += chunk; });
    child.on("error", reject);
    child.on("close", code => {
      if (code === 0) resolve(stdout);
      else reject(new Error(`${path.basename(command)} ${args[0]} failed with exit code ${code}:\n${stderr}`));
    });
    child.stdin.end(options.input ?? "");
  });
}
