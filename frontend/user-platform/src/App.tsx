import LocalContextNote from "./LocalContextNote";

import { UsagePanel, type Usage } from "./academic/UsagePanel";
import { MonitoringProvider, MonitoringIndicator } from "./academic/Monitoring";
import { useCallback, useEffect, useRef, useState } from "react";
import { getArchive, request } from "./api";
import { useAuth } from "./auth";
import { isDesktopClient, serverHost } from "./clientConfig";
import AccountPage, { accountPages } from "./academic/AccountPage";
import ContextPage from "./academic/ContextPage";
import PapersPage from "./academic/PapersPage";
import { useResource } from "./academic/shared";
import { RelativeTime } from "./academic/RelativeTime";
import {
  OnboardingProvider,
  TourMenuButton,
} from "./onboarding/OnboardingContext";
import FirstSession from "./onboarding/FirstSession";
import Spotlight from "./onboarding/Spotlight";

const loadUsage = () => request<Usage>("/api/usage");
const loadSummary = async () => {
  const [activity, archive] = await Promise.allSettled([
    request<{
      screened_24h: number;
      saved_total: number;
      as_of: string;
    }>("/api/metrics/activity"),
    getArchive(),
  ]);
  return {
    screened:
      activity.status === "fulfilled" ? activity.value.screened_24h : null,
    saved:
      activity.status === "fulfilled"
        ? activity.value.saved_total
        : archive.status === "fulfilled"
          ? archive.value.items.length
          : null,
    refreshed:
      activity.status === "fulfilled"
        ? new Date(activity.value.as_of)
        : archive.status === "fulfilled"
          ? new Date()
          : null,
  };
};
export default function App() {
  const { session, signOut, activeServer, switchServer } = useAuth();
  const serverName = activeServer?.name ?? "This site's server";
  const host = serverHost(activeServer?.url ?? "");
  const [hash, setHash] = useState(window.location.hash);
  const [revision, setRevision] = useState(0);
  const [edition, setEdition] = useState<{
    hash: string;
    text: string | null;
  }>();
  const updateEdition = useCallback(
    (text: string | null) => setEdition({ hash, text }),
    [hash],
  );
  const menu = useRef<HTMLDetailsElement>(null);
  const hosted = Boolean(signOut);
  const [usageRevision, setUsageRevision] = useState(0);
  useEffect(() => {
    if (!hosted) return;
    const refresh = () => setUsageRevision(value => value + 1);
    const timer = window.setInterval(refresh, 60000);
    window.addEventListener("focus", refresh);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [hosted]);
  const fetchUsage = useCallback(() => hosted ? loadUsage() : Promise.resolve(null), [hosted, session.tenant.id]);
  const usage = useResource(fetchUsage, revision + usageRevision);
  const paused = [usage.data?.classifications, usage.data?.monthly_classifications].filter(q => q && q.limit !== null && q.used >= q.limit);
  const summary = useResource(loadSummary, revision);
  const route = hash.replace(/^#\//, "").split("?")[0] || "new";
  useEffect(() => {
    const changed = () => {
      setHash(window.location.hash);
      if (menu.current) menu.current.open = false;
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && menu.current?.open) {
        menu.current.open = false;
        menu.current.querySelector("summary")?.focus();
      }
    };
    const outside = (event: MouseEvent) => {
      if (menu.current && !menu.current.contains(event.target as Node))
        menu.current.open = false;
    };
    window.addEventListener("hashchange", changed);
    window.addEventListener("keydown", escape);
    window.addEventListener("click", outside);
    return () => {
      window.removeEventListener("hashchange", changed);
      window.removeEventListener("keydown", escape);
      window.removeEventListener("click", outside);
    };
  }, []);
  useEffect(() => {
    document.title = `baskr — ${{ new: "Flagged publications", saved: "Saved papers", "lab-context": "Lab context", ...accountPages }[route] ?? "Research review"}`;
    if (route === "logout") {
      window.location.hash = "#/";
      signOut?.();
    }
  }, [route]);
  return (
    <OnboardingProvider autoLaunch={false} tenantId={session.tenant.id}>
      <MonitoringProvider key={session.tenant.id}>
      <a
        className="skip-link"
        href="#main"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("main")?.focus();
        }}
      >
        Skip to content
      </a>
      <div className="site-masthead">
        <header className="site-header">
          <a className="brand" href="#/" aria-label="baskr home">
            <img src="/shark-logo-white.png" alt="" />
            <span>baskr</span>
          </a>
          <nav aria-label="Main navigation">
            {[
              ["new", "#/", "Research review"],
              ["saved", "#/saved", "Saved papers"],
              ["lab-context", "#/lab-context", "Lab context"],
            ].map(([key, url, title]) => (
              <a
                key={key}
                href={url}
                data-tour={
                  key === "new"
                    ? "nav-review"
                    : key === "saved"
                      ? "nav-saved"
                      : key === "lab-context"
                        ? "nav-lab-context"
                        : undefined
                }
                aria-current={route === key ? "page" : undefined}
              >
                {title}
              </a>
            ))}
          </nav>
          <div className="review-summary">
            <section className="activity" aria-label="Workspace activity">
              <dl>
                <div>
                  <dt>Screened · past 24h</dt>
                  <dd>{summary.data?.screened?.toLocaleString() ?? "—"}</dd>
                </div>
                <div>
                  <dt>Total papers saved · all time</dt>
                  <dd>{summary.data?.saved?.toLocaleString() ?? "—"}</dd>
                </div>
                <div>
                  <dt>Page data refreshed</dt>
                  <dd>
                    <RelativeTime date={summary.data?.refreshed} />
                  </dd>
                </div>
              </dl>
            </section>
            <p className="edition">
              <time
                aria-label={new Date().toLocaleDateString(undefined, {
                  dateStyle: "full",
                })}
              >
                <span className="edition-full">
                  {new Date().toLocaleDateString(undefined, {
                    weekday: "long",
                    day: "numeric",
                    month: "long",
                    year: "numeric",
                  })}
                </span>
                <span className="edition-compact">
                  {new Date().toLocaleDateString(undefined, {
                    weekday: "long",
                    day: "numeric",
                    month: "short",
                    year: "numeric",
                  })}
                </span>
              </time>
              <br />
              <span className="edition-detail">
                {["new", "saved", "search"].includes(route)
                  ? ((edition?.hash === hash ? edition.text : null) ??
                    "Loading papers…")
                  : route === "lab-context"
                    ? "Lab context"
                    : (accountPages[route] ?? "Workspace")}
              </span>
            </p>
          </div>
          <details ref={menu} className="account-menu">
            <summary
              className="account-trigger"
              aria-label={`Account menu for ${session.tenant.name}`}
              title="Account menu"
            >
              <svg
                className="profile-icon"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
                aria-hidden="true"
              >
                <circle cx="12" cy="9" r="3" />
                <path d="M5 19c.8-3.2 3.1-5 7-5s6.2 1.8 7 5" />
              </svg>
            </summary>
            <div className="account-dropdown">
              <p>
                {session.tenant.name}
                <span>Research workspace</span>
              </p>
              <div className="account-server">
                <span className="sr-only">Connected server: </span>
                <strong>{serverName}</strong>
                {host !== serverName && <span>{host}</span>}
                <button className="text-button" onClick={switchServer}>Switch server</button>
              </div>
              {Object.entries(accountPages).map(([key, title]) => (
                <a
                  key={key}
                  href={`#/${key}`}
                  aria-current={route === key ? "page" : undefined}
                >
                  {title}
                </a>
              ))}
              {signOut && <UsagePanel usage={usage.data} />}
              <TourMenuButton />
              {signOut && (<button className="logout-link text-button" onClick={signOut}>
                Log out
              </button>)}
            </div>
          </details>
        </header>
      </div>
      <LocalContextNote key={activeServer?.url ?? ""} />

      {route === "new" && paused.length > 0 && <p role="status">Monitoring paused until {new Date(paused.map(q => q?.resets_at ?? "").sort().pop()!).toLocaleString()}. Waiting papers will be screened when capacity returns.</p>}
      <FirstSession key={`${activeServer?.url ?? ""}:${session.tenant.id}`} tenant={session.tenant.id} server={activeServer?.url} />
      {route === "new" || route === "saved" || route === "search" ? (
        <PapersPage
          key={`${session.tenant.id}:${hash}`}
          saved={route === "saved"}
          semanticQuery={
            route === "search"
              ? (new URLSearchParams(hash.split("?")[1] ?? "").get("q") ?? "")
              : undefined
          }
          onChange={() => setRevision((n) => n + 1)}
          onSummary={updateEdition}
        />
      ) : route === "lab-context" ? (
        <ContextPage />
      ) : (
        <AccountPage key={route} page={route} />
      )}
      <footer className="site-footer">
        <MonitoringIndicator />
        <span>baskr</span>
        <span>{session.tenant.name}</span>
        {(activeServer?.url || isDesktopClient()) && <span>
          {host === serverName ? host : `${serverName} (${host})`}
        </span>}
      </footer>
      <Spotlight />
      </MonitoringProvider>
    </OnboardingProvider>
  );
}
