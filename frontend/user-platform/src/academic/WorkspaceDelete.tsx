import { useState } from "react";
import { scopedRequest } from "../api";
import { forgetSessionToken, getSessionScope, signOutForSession } from "../auth";

export default function WorkspaceDelete({ name }: { name: string }) {
  const [open, setOpen] = useState(() => window.location.hash === "#/account?control=delete");
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!open) return <button onClick={() => setOpen(true)}>Delete my workspace</button>;
  return <form onSubmit={async event => {
    event.preventDefault();
    if (typed !== name || busy) return;
    setBusy(true);
    const scope = getSessionScope();
    try {
      await scopedRequest(
        scope,
        "/api/workspace/delete",
        {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name: typed})},
        { abortOnSessionChange: false },
      );
      signOutForSession(scope);
      // After a switch, only the deleted workspace's own token is removed.
      await forgetSessionToken(scope);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Deletion failed.");
      setBusy(false);
    }
  }}>
    <h2>Delete my workspace</h2>
    <p>This permanently removes your research context, history, saved papers and preferences.
      Your token is revoked and monitoring stops. Export your workspace first if you want a copy.</p>
    <label>Type {name} to confirm irreversible deletion
      <input value={typed} onChange={event => setTyped(event.target.value)} disabled={busy} />
    </label>
    <button disabled={typed !== name || busy}>Permanently delete workspace</button>
    <button type="button" disabled={busy} onClick={() => {setTyped(""); setOpen(false);}}>Cancel</button>
    {error && <p role="alert">{error}</p>}
  </form>;
}
