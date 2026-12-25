import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import { request } from "../api";

export type Check = {
  id: string;
  status: string;
  explanation: string;
  remedy: string;
  passed_prefilter?: number;
  classified?: number;
  pending?: number;
  discarded?: number;
  errors?: number;
  last_error?: string;
  last_success?: string;
  next_run?: string;
  fetched?: number;
  count?: number;
  flagged?: number;
  time?: string;
};
const Diagnostics = createContext<Check[]>([]);
export function MonitoringProvider({ children }: { children: ReactNode }) {
  const [checks, setChecks] = useState<Check[]>([]);
  useEffect(() => {
    let active = true;
    async function refresh() {
      try {
        const data = await request<{ checks: Check[] }>("/api/setup/status");
        if (active) setChecks(data.checks ?? []);
      } catch {
        if (active)
          setChecks([
            {
              id: "connection",
              status: "error",
              explanation: "Monitoring status could not be loaded.",
              remedy: "Check the backend connection.",
            },
          ]);
      }
    }
    void refresh();
    const timer = setInterval(refresh, 30000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);
  return <Diagnostics.Provider value={checks}>{children}</Diagnostics.Provider>;
}
export function MonitoringIndicator() {
  const checks = useContext(Diagnostics);
  const [notice, setNotice] = useState("");
  const attention = checks.some((c) => ["warning", "error"].includes(c.status));
  return (
    <details>
      <summary>
        {attention
          ? "Monitoring needs attention"
          : checks.length > 0 && checks.every((c) => c.status === "ok")
            ? "Monitoring healthy"
            : "Monitoring pending"}
      </summary>
      <ul>
        {checks.map((c) => (
          <li key={c.id}>
            <strong>
              {c.id.replace(/_/g, " ")} · {c.status}
            </strong>{" "}
            {c.explanation} {c.status !== "ok" && c.remedy}
            {(c.fetched !== undefined || c.classified !== undefined) && (
              <div>
                {c.fetched !== undefined && `New papers ${c.fetched} / `}Passed pre-filter {c.passed_prefilter}{" "}
                / Classified {c.classified} / Flagged {c.flagged} {c.discarded !== undefined && `/ Discarded ${c.discarded} `}
                {Boolean(c.pending) && `/ Pending ${c.pending} `}/ Errors{" "}
                {c.errors}
              </div>
            )}
            {c.next_run && (
              <div>Next check {new Date(c.next_run).toLocaleString()}</div>
            )}
            {c.last_success && (
              <div>
                Last successful call {new Date(c.last_success).toLocaleString()}
              </div>
            )}
            {c.last_error && (
              <div>
                Last failed call {new Date(c.last_error).toLocaleString()}
              </div>
            )}
            {c.time && " " + new Date(c.time).toLocaleString()}
            {["embedding", "classification"].includes(c.id) && (
              <button
                onClick={async () => {
                  try {
                    const result = await request<{ outcome?: string }>(
                      "/api/setup/test/" + c.id,
                      { method: "POST" },
                    );
                    setNotice(c.id + " test: " + (result.outcome ?? "unknown"));
                  } catch {
                    setNotice("Test unavailable. Wait one minute and retry.");
                  }
                }}
              >
                Test now
              </button>
            )}
          </li>
        ))}
      </ul>
      <span role="status">{notice}</span>
    </details>
  );
}
export function emptyReason(checks: Check[]) {
  const failure = checks.find((c) => c.status === "error");
  if (failure) return failure.explanation + " " + failure.remedy;
  const index = checks.find(
    (c) => c.id === "context_index" && c.status === "warning",
  );
  if (index) return index.explanation + " " + index.remedy;
  const counts = checks.find((c) => c.id === "counts");
  if (counts?.pending) return `Awaiting classification for ${counts.pending}.`;
  if (counts?.fetched !== undefined && !counts.flagged)
    return (
      "Checked " + counts.fetched + " new papers. None matched your context."
    );
  if (counts?.flagged) return "The last check flagged " + counts.flagged + " papers. Check your feed filters and saved papers.";
  const next = checks.find((c) => c.id === "scheduler")?.next_run;
  return (
    "Waiting for the first check" +
    (next ? ", next run at " + new Date(next).toLocaleString() : "") +
    "."
  );
}
export function MonitoringEmpty() {
  const checks = useContext(Diagnostics);
  if (checks.some((c) => c.id === "context" && c.count === 0))
    return <a href="#/lab-context">Add context to start flagging papers</a>;
  return <>{emptyReason(checks)}</>;
}
