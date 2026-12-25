import http from "node:http";
import type { AddressInfo } from "node:net";

export const EMBEDDING_DIMS = 768;

/** The same text always gets the same vector, and shared words bring texts closer. */
function embed(text: string): number[] {
  const vector = new Array<number>(EMBEDDING_DIMS).fill(0.001);
  for (const word of text.toLowerCase().match(/\w+/g) ?? []) {
    let hash = 7;
    for (const char of word) hash = (hash * 31 + char.charCodeAt(0)) % 1_000_003;
    vector[hash % EMBEDDING_DIMS] += 1;
  }
  return vector;
}

/** Answers for Ollama and Anthropic on this computer, so no test can reach a
 * paid service. Requests are kept, so tests can check what a server sent. */
export class Providers {
  readonly prompts: string[] = [];
  private constructor(private readonly server: http.Server, readonly url: string) {}

  static async start(): Promise<Providers> {
    let providers: Providers;
    const server = http.createServer(async (request, response) => {
      let raw = "";
      for await (const chunk of request) raw += chunk;
      const reply = (status: number, body: unknown) => {
        response.writeHead(status, { "content-type": "application/json" });
        response.end(JSON.stringify(body));
      };
      if (request.method === "POST" && request.url === "/api/embed") {
        const { input } = JSON.parse(raw) as { input: string[] };
        return reply(200, { embeddings: input.map(embed) });
      }
      if (request.method === "POST" && request.url === "/v1/messages") {
        const body = JSON.parse(raw) as { model: string; messages: { content: string }[] };
        providers.prompts.push(body.messages[0].content);
        return reply(200, {
          id: "msg_test", type: "message", role: "assistant", model: body.model,
          content: [{ type: "text", text: JSON.stringify([{ type: "finding", text: "Extracted by the test model" }]) }],
          stop_reason: "end_turn", stop_sequence: null, usage: { input_tokens: 1, output_tokens: 1 },
        });
      }
      return reply(404, { error: `The test provider has no ${request.method} ${request.url}.` });
    });
    await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
    providers = new Providers(server, `http://127.0.0.1:${(server.address() as AddressInfo).port}`);
    return providers;
  }

  async stop(): Promise<void> {
    this.server.closeAllConnections();
    await new Promise(resolve => this.server.close(resolve));
  }
}
