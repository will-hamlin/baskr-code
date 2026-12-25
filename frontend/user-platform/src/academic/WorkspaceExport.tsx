import { useState } from "react";
import { getAuthToken } from "../auth";
import { apiFetch } from "../clientConfig";

export default function WorkspaceExport() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function download() {
    setBusy(true);
    setError("");
    try {
      const token = getAuthToken();
      const response = await apiFetch("/api/workspace/export", {
        headers: token ? { Authorization: "Bearer " + token } : {},
      });
      if (!response.ok) throw new Error(
        response.status === 413 ? "Workspace exceeds the 64 MiB export limit." :
        "Export failed (" + response.status + ")."
      );
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "baskr-workspace.zip";
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Export failed.");
    } finally {
      setBusy(false);
    }
  }
  return <section>
    <button disabled={busy} onClick={download}>{busy ? "Exporting…" : "Export my workspace"}</button>
    {error && <p role="alert">{error}</p>}
  </section>;
}
