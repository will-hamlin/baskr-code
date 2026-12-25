import { describe, expect, it } from "vitest";
import { LOCAL_BACKEND_ORIGIN, backendOrigin } from "../backend-origin.mjs";

describe("backend origin", () => {
  it("defaults to a backend on this computer", () => {
    expect(backendOrigin({})).toBe(LOCAL_BACKEND_ORIGIN);
    expect(backendOrigin({ BACKEND_ORIGIN: "  " })).toBe(LOCAL_BACKEND_ORIGIN);
  });
  it("accepts a local or https backend", () => {
    expect(backendOrigin({ BACKEND_ORIGIN: "http://127.0.0.1:8000" })).toBe("http://127.0.0.1:8000");
    expect(backendOrigin({ BACKEND_ORIGIN: "https://api.example.org/" })).toBe("https://api.example.org");
  });
  it("rejects plain http to a remote host and malformed values", () => {
    expect(() => backendOrigin({ BACKEND_ORIGIN: "http://api.example.org" })).toThrow();
    expect(() => backendOrigin({ BACKEND_ORIGIN: "not a url" })).toThrow();
  });
});
