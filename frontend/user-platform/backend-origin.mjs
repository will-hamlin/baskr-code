// The backend that the development server sends /api requests to: one on this
// computer, unless BACKEND_ORIGIN names another.
export const LOCAL_BACKEND_ORIGIN = "http://127.0.0.1:8000";

export function backendOrigin(env = process.env) {
  const value = (env.BACKEND_ORIGIN ?? "").trim();
  if (!value) return LOCAL_BACKEND_ORIGIN;
  if (!URL.canParse(value)) {
    throw new Error(`BACKEND_ORIGIN is not a valid URL: ${value}`);
  }
  const url = new URL(value);
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
  if (url.protocol !== "https:" && !(local && url.protocol === "http:")) {
    throw new Error("BACKEND_ORIGIN must use https, or http for a backend on this computer.");
  }
  return url.origin;
}
