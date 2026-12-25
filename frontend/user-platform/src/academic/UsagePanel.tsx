import { useEffect, useState } from "react";
import {
  dismissRotatedToken,
  getPendingRotatedTokens,
  getSessionScope,
  rotateSessionToken,
  subscribeRotatedToken,
  type PendingRotatedToken,
} from "../auth";

export type Usage = Record<string, { used: number, limit: number | null, resets_at: string | null }>;

export function UsagePanel({ usage }: { usage?: Usage | null }) {
  const [rotatedId, setRotatedId] = useState<string | null>(null);
  const [pending, setPending] = useState<PendingRotatedToken[]>(getPendingRotatedTokens);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => subscribeRotatedToken(() => setPending(getPendingRotatedTokens())), []);
  const rotated = rotatedId ? pending.find(item => item.id === rotatedId) ?? null : null;
  const notice = !rotated
    ? ""
    : !rotated.saved
      ? `This token is for ${rotated.host}. It was not saved on this device.`
      : rotated.switched
        ? `This token is for ${rotated.host}. Your saved sign-in for that server was updated.`
        : "";
  async function rotate() {
    if (!window.confirm("Replace your access token? The current token will stop working immediately.")) return;
    setBusy(true);
    setError("");
    try {
      // The new token belongs to this server and sign-in, even if the person has
      // moved to another one by the time it arrives.
      const scope = getSessionScope();
      const { id } = await rotateSessionToken(scope);
      setRotatedId(id);
    } catch {
      setError("Could not rotate the token.");
    } finally {
      setBusy(false);
    }
  }
  return <details><summary>Workspace usage and access</summary>
    {usage && Object.entries(usage).map(([key, value]) => <p key={key}>{key.replace(/_/g, " ")} {value.used}{key !== "waiting_papers" && <> / {value.limit ?? "unlimited"}</>}</p>)}
    {rotated ? <><p>Save this token now. It cannot be recovered and is the only way back into your workspace.</p>
      {notice && <p role="status">{notice}</p>}
      <code>{rotated.token}</code><button className="secondary-button" onClick={() => navigator.clipboard.writeText(rotated.token).catch(() => setError("Select and copy the token manually."))}>Copy token</button>
      <button className="secondary-button" onClick={() => { setRotatedId(null); dismissRotatedToken(rotated.id); }}>I have saved it</button></> :
      <button disabled={busy} onClick={rotate}>Rotate access token</button>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
