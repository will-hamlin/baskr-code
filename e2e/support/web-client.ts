import { spawn, type ChildProcess } from "node:child_process";
import path from "node:path";
import { createInterface } from "node:readline";
import { cleanEnv, ROOT, stopProcess } from "./process";

/** The built web client, served by the same script that people install. */
export class WebClient {
  private constructor(private readonly child: ChildProcess, readonly origin: string) {}

  static async start(): Promise<WebClient> {
    const child = spawn(process.execPath, [path.join(ROOT, "installers/client/serve-web-client.mjs"), "--port", "0"],
      { env: cleanEnv(), stdio: ["ignore", "pipe", "inherit"], windowsHide: true });
    const origin = await new Promise<string>((resolve, reject) => {
      child.once("exit", code => reject(new Error(`The web client stopped with exit code ${code}.`)));
      createInterface(child.stdout).on("line", line => {
        const match = line.match(/^baskr web client: (http:\/\/127\.0\.0\.1:\d+)\/$/);
        if (match) resolve(match[1]);
      });
    });
    return new WebClient(child, origin);
  }

  stop(): Promise<void> { return stopProcess(this.child); }
}
