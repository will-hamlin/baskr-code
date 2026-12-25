import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { captureRequestScope, getContext, getAllFlaggedEntries, scopedRequest } from "./api";
import { AUTH_REQUIRED_EVENT, AUTH_TOKEN_KEY, getAuthToken, setAuthToken } from "./auth";
import { removeServerProfile, saveServerProfile, setActiveServer } from "./clientConfig";

function response(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: vi.fn().mockResolvedValue(body),
    text: vi.fn().mockResolvedValue(JSON.stringify(body)),
  } as unknown as Response;
}

describe("authenticated API requests", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
    window.sessionStorage.setItem(AUTH_TOKEN_KEY, "tab-token");
  });

  it("adds the tab token to backend requests", async () => {
    vi.mocked(fetch).mockResolvedValue(response({ items: [] }));

    await expect(getContext()).resolves.toEqual({ items: [] });
    const [, init] = vi.mocked(fetch).mock.calls[0];
    expect(new Headers(init?.headers).get("Authorization")).toBe(
      "Bearer tab-token",
    );
  });

  it("links readers to the publisher before a direct PDF", async () => {
    vi.mocked(fetch).mockResolvedValue(response({ items: [{
      id: "paper", source: "arxiv", title: "Paper", authors: [], label: "ANSWERS",
      flagged_at: "2026-09-06T00:00:00Z", url: "https://example.org/article",
      pdf_url: "https://example.org/article.pdf", doi: "10.1/paper",
    }], total: 1 }));
    const [entry] = await getAllFlaggedEntries();
    expect(entry.paper.url).toBe("https://example.org/article");
  });

  it("clears the token and reopens auth when the backend returns 401", async () => {
    vi.mocked(fetch).mockResolvedValue(response({ detail: "Unauthorized" }, 401));
    const onAuthRequired = vi.fn();
    window.addEventListener(AUTH_REQUIRED_EVENT, onAuthRequired, { once: true });

    await expect(getContext()).rejects.toThrow();
    expect(window.sessionStorage.getItem(AUTH_TOKEN_KEY)).toBeNull();
    expect(onAuthRequired).toHaveBeenCalledOnce();
  });

  describe("with another server active", () => {
    afterEach(() => {
      removeServerProfile("lab");
      localStorage.clear();
    });
    const useLab = () => {
      saveServerProfile({ id: "lab", name: "Lab", url: "https://lab.example.org" });
      setActiveServer("lab");
    };

    it("sends that server only its own token", async () => {
      vi.mocked(fetch).mockImplementation(async () => response({ items: [] }));
      useLab();
      await getContext();
      setAuthToken("lab-token");
      await getContext();
      const sent = vi.mocked(fetch).mock.calls.map(([url, init]) => [url, new Headers(init?.headers).get("Authorization")]);
      expect(sent).toEqual([
        ["https://lab.example.org/api/context", null],
        ["https://lab.example.org/api/context", "Bearer lab-token"],
      ]);
    });

    it("sends nothing for a scope whose session has ended", async () => {
      vi.mocked(fetch).mockImplementation(async () => response({}));
      const scope = captureRequestScope();
      await scopedRequest(scope, "/api/context");
      expect(fetch).toHaveBeenCalledTimes(1);
      useLab();
      await expect(scopedRequest(scope, "/api/context")).rejects.toMatchObject({
        name: "AbortError", message: "Server or session changed before the request completed.",
      });
      // The same server with a new sign-in is still a different session.
      setActiveServer(null);
      setAuthToken("next-token");
      await expect(scopedRequest(scope, "/api/context")).rejects.toMatchObject({ name: "AbortError" });
      expect(fetch).toHaveBeenCalledTimes(1);
    });

    it("ignores a late 401 from the previous server", async () => {
      let finish!: (value: Response) => void;
      vi.mocked(fetch).mockReturnValue(new Promise(done => { finish = done; }));
      const late = getContext();
      useLab();
      setAuthToken("lab-token");
      finish(response({ detail: "Unauthorized" }, 401));
      await expect(late).rejects.toThrow("Unauthorized");
      expect(getAuthToken()).toBe("lab-token");
    });
  });
});
