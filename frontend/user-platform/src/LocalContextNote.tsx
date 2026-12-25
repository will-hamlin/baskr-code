import { useEffect, useState } from "react";
import { apiFetch } from "./clientConfig";

export default function LocalContextNote() {
  const [provider, setProvider] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    apiFetch("/api/workspace/instance", { signal: controller.signal })
      .then(response => response.ok ? response.json() : undefined)
      .then(info => {
        if (info?.local_mode) setProvider(info.embedding_provider + " and " + info.classification_provider);
      }).catch(() => {});
    return () => controller.abort();
  }, []);
  return provider ? <p className="table-foot">This instance stores your context and uses {provider} to compare papers with it.</p> : null;
}
