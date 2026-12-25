import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  apiFetch,
  getActiveServer,
  getSavedServers,
  isConnectionLink,
  isDesktopClient,
  normalizeServerUrl,
  parseConnectionInput,
  probeServer,
  serverHost,
  type ProbeResult,
} from "../../clientConfig";

export interface ServerTarget {
  /** "" is the server that served the page. */
  url: string;
  /** The name the server gave when it was tested. */
  name?: string;
}

export interface ServerActions {
  hasSavedSignIn: (url: string) => Promise<boolean>;
  openSaved: (server: ServerTarget) => Promise<void>;
  openLocal: (server: ServerTarget) => Promise<void>;
  forget: (id: string) => void;
}

export interface TokenEntryScreenProps {
  onSubmit: (token: string, remember?: boolean, server?: ServerTarget) => Promise<void>;
  actions?: ServerActions;
  /** The open workspace this screen covers, if there is one. */
  returnTo?: string;
  notice?: string;
  /** False when the site that served this page has no server behind it. */
  siteServer?: boolean;
  /** Called when a token that cannot be shown again is on screen. */
  onIssued?: () => void;
}

/** Where the form starts, from the address and then the active server. */
function startingPoint() {
  const hash = window.location.hash;
  // These links belong to the site that serves them, not to a saved server.
  const siteInvite = hash.match(/^#\/invite\/([\w-]+)$/)?.[1];
  if (siteInvite) return { server: "", code: siteInvite, error: "" };
  if (hash.startsWith("#/connect?")) {
    try {
      const { serverUrl, inviteCode } = parseConnectionInput(hash);
      return { server: serverUrl, code: inviteCode ?? "", error: "" };
    } catch (error) {
      return { server: "", code: "", error: message(error) };
    }
  }
  return { server: getActiveServer()?.url ?? "", code: "", error: "" };
}

function message(reason: unknown) {
  if (reason instanceof TypeError) return "Could not reach the server. Check the address and your connection.";
  return reason instanceof Error ? reason.message : "Baskr could not verify the token.";
}

/** The origin that credentials typed on this screen are for, or null while the
 * address is incomplete. This site's own address is the default server. */
function originOf(server: string): string | null {
  try {
    const { serverUrl } = parseConnectionInput(server);
    return !isDesktopClient() && serverUrl === window.location.origin ? "" : serverUrl;
  } catch {
    return null;
  }
}

function sendsPlainText(server: string) {
  try {
    return normalizeServerUrl(server).insecureHttp;
  } catch {
    return false;
  }
}

const healthLabels: Record<string, string> = { ok: "Healthy", degraded: "Degraded", down: "Down" };

function ServerStatusCard({ probe }: { probe: ProbeResult }) {
  const { info, health } = probe;
  if (!info) return null;
  const problems = [["Postgres", health?.postgres], ["Redis", health?.redis], ["Scheduler", health?.scheduler]]
    .filter(([, value]) => value && !["ok", "running", "up", "healthy"].includes(value))
    .map(([name, value]) => `${name}: ${value}`);
  return (
    <div className="server-status" role="status" aria-label="Server status">
      <h3>{info.server_name || serverHost(probe.serverUrl)}</h3>
      <p>{serverHost(probe.serverUrl)}</p>
      <dl>
        <div><dt>Version</dt><dd>{info.version || "Not reported"}</dd></div>
        <div><dt>Embeddings</dt><dd>{info.embedding_provider || "Not reported"}</dd></div>
        <div>
          <dt>Classification</dt>
          <dd>{[info.classification_provider, info.classification_model].filter(Boolean).join(", ") || "Not reported"}</dd>
        </div>
        <div>
          <dt>Health</dt>
          <dd data-health={health?.status}>
            {health ? healthLabels[health.status] ?? health.status : "Not reported"}
            {problems.length > 0 && <small>{problems.join(", ")}</small>}
          </dd>
        </div>
      </dl>
    </div>
  );
}

export default function TokenEntryScreen({ onSubmit, actions, returnTo, notice, siteServer = true, onIssued }: TokenEntryScreenProps) {
  const desktop = isDesktopClient();
  const ownServer = !desktop && siteServer;
  const [start] = useState(startingPoint);
  const [server, setServer] = useState(start.server);
  const [servers, setServers] = useState(getSavedServers);
  const [probe, setProbe] = useState<ProbeResult>();
  const [testing, setTesting] = useState(false);
  const [resumable, setResumable] = useState(false);
  const [code, setCode] = useState(start.code);
  const [invite, setInvite] = useState(Boolean(start.code));
  const [name, setName] = useState("");
  const [issued, setIssued] = useState<{ token: string; server: ServerTarget }>();
  const [remember, setRemember] = useState(desktop);
  const [token, setToken] = useState("");
  const [error, setError] = useState(start.error);
  const [submitting, setSubmitting] = useState(false);
  const latestProbe = useRef(0);
  const origin = useRef(originOf(start.server) ?? "");
  const custom = servers.filter(item => item.url);

  // Offer a sign-in that is already stored for the chosen server.
  const hasSavedSignIn = useRef(actions?.hasSavedSignIn);
  hasSavedSignIn.current = actions?.hasSavedSignIn;
  useEffect(() => {
    let active = true;
    setResumable(false);
    let url: string;
    try {
      url = normalizeServerUrl(server).url;
    } catch {
      return;
    }
    hasSavedSignIn.current?.(url).then(found => { if (active) setResumable(found); }).catch(() => {});
    return () => { active = false; };
  }, [server]);

  const chooseServer = (next: string) => {
    latestProbe.current++;
    setTesting(false);
    setProbe(undefined);
    setServer(next);
    setError("");
    // What was entered for one server must not be sent to another. An address
    // that is still incomplete is compared once it is complete.
    const chosen = originOf(next);
    if (chosen === null || chosen === origin.current) return;
    origin.current = chosen;
    setToken("");
    setCode("");
    setName("");
    setIssued(undefined);
    setInvite(false);
  };

  /** Splits a connection link into its fields and returns the server address. */
  const applyLink = (text: string) => {
    const { serverUrl, inviteCode } = parseConnectionInput(text);
    chooseServer(serverUrl);
    if (inviteCode) {
      setInvite(true);
      setCode(inviteCode);
    }
    return serverUrl;
  };

  const changeServer = (next: string) => {
    // A link typed by hand is incomplete until the field loses focus, so only
    // text that arrives at once, such as a paste, is split straight away.
    if (isConnectionLink(next) && Math.abs(next.length - server.length) !== 1) {
      try {
        applyLink(next);
        return;
      } catch {
        /* Keep the text; it is checked again before it is used. */
      }
    }
    chooseServer(next);
  };

  const target = (): ServerTarget => {
    const { serverUrl } = parseConnectionInput(server);
    const url = originOf(server) ?? serverUrl;
    if (!url && !ownServer) throw new Error("Enter a baskr server URL.");
    const tested = probe?.ok && probe.serverUrl === serverUrl;
    return { url, name: tested ? probe.info?.server_name : undefined };
  };

  const run = async (work: () => Promise<void>) => {
    setError("");
    setSubmitting(true);
    try {
      await work();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setSubmitting(false);
    }
  };

  const testConnection = async (event: FormEvent) => {
    event.preventDefault();
    let address = server;
    try {
      if (isConnectionLink(server)) address = applyLink(server);
    } catch {
      /* The check below reports what is wrong with the address. */
    }
    const current = ++latestProbe.current;
    setProbe(undefined);
    setTesting(true);
    const result = await probeServer(address);
    if (current !== latestProbe.current) return;
    setProbe(result);
    setTesting(false);
  };

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    void run(async () => {
      if (issued) return onSubmit(issued.token, remember, issued.server);
      const chosen = target();
      if (!invite) return onSubmit(token.trim(), remember, chosen);
      const response = await apiFetch("/api/invites/redeem", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: code.trim(), workspace_name: name }),
      }, chosen.url);
      if (!response.ok) throw new Error(response.status === 429 ? "Too many attempts. Try again later." : "This invite cannot be redeemed.");
      setIssued({ token: (await response.json()).token, server: chosen });
      onIssued?.();
      // The invite is spent, so it must not stay in the address.
      if (/^#\/(invite\/|connect\?)/.test(window.location.hash)) window.history.replaceState(null, "", "#/");
    });
  };

  const openSaved = () => run(async () => {
    const chosen = target();
    try {
      await actions?.openSaved(chosen);
    } catch (reason) {
      // A rejected sign-in has been removed, so stop offering it.
      setResumable(Boolean(await actions?.hasSavedSignIn(chosen.url).catch(() => false)));
      throw reason;
    }
  });

  const copyToken = async () => {
    try {
      await navigator.clipboard.writeText(issued?.token ?? "");
    } catch {
      setError("Select and copy the token manually.");
    }
  };

  const busy = submitting || testing;
  return (
    <main className="auth-page">
      <section className="auth-card">
        <div className="brand">
          <img src="/shark-logo-white.png" alt="" />
          <span>baskr</span>
        </div>
        <h1>{issued ? "Save your access token" : invite ? "Create your workspace" : "Open your workspace"}</h1>
        {notice && !issued && <p className="auth-notice" role="status">{notice}</p>}
        {!issued && <section className="server-connection" aria-labelledby="server-connection-title">
          <h2 id="server-connection-title">Server connection</h2>
          {(custom.length > 0 || ownServer) && <div className="server-chips" role="group" aria-label="Saved servers">
            {ownServer && <span className="server-chip">
              <button type="button" aria-pressed={!server.trim()} disabled={submitting} onClick={() => chooseServer("")}>This site's server</button>
            </span>}
            {custom.map(item => <span className="server-chip" key={item.id}>
              <button type="button" title={item.url} aria-pressed={server === item.url} disabled={submitting} onClick={() => chooseServer(item.url)}>{item.name}</button>
              {actions && <button type="button" className="server-forget" aria-label={`Remove ${item.name}`} disabled={submitting} onClick={() => {
                if (!window.confirm(`Remove ${item.name} and its saved sign-in from this device?`)) return;
                actions.forget(item.id);
                setServers(getSavedServers());
                if (server === item.url) chooseServer("");
              }}>×</button>}
            </span>)}
          </div>}
          <form onSubmit={testConnection} noValidate>
            <label htmlFor="server-url">Server URL or connection link</label>
            <input
              id="server-url"
              type="text"
              inputMode="url"
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              autoFocus={desktop && !start.server}
              placeholder="https://baskr.example.org or baskr://connect?..."
              value={server}
              disabled={submitting}
              onChange={event => changeServer(event.target.value)}
              onBlur={() => {
                if (!isConnectionLink(server)) return;
                try {
                  applyLink(server);
                } catch (reason) {
                  setError(message(reason));
                }
              }}
            />
            {ownServer && <p className="server-hint">Leave this empty to use this site's server.</p>}
            {sendsPlainText(server) && <p className="server-warning" role="note">
              Unencrypted HTTP sends tokens in plain text. Use HTTPS outside localhost or a trusted VPN.
            </p>}
            <button type="submit" className="secondary-button" disabled={busy}>{testing ? "Testing…" : "Test connection"}</button>
          </form>
          {probe?.error && <p className="server-error" role="alert">{probe.error}</p>}
          {probe?.ok && <ServerStatusCard probe={probe} />}
          {probe?.info?.auth_mode === "local_open" && actions &&
            <button type="button" className="primary-button" disabled={busy} onClick={() => run(() => actions.openLocal(target()))}>Open local workspace</button>}
          {resumable && actions &&
            <button type="button" className="secondary-button" disabled={busy} onClick={openSaved}>Use saved sign-in</button>}
        </section>}
        {!invite && <p className="muted">
          Enter the access token issued for your research team.
        </p>}
        {!issued && <button type="button" className="text-button" onClick={() => { setInvite(!invite); setError(""); }} disabled={submitting}>
          {invite ? "Use an access token" : "Have an invite code?"}
        </button>}
        <form onSubmit={handleSubmit}>
          {issued ? <>
            <p>This token cannot be recovered. It is the only way back into your workspace.</p>
            <code className="issued-token">{issued.token}</code>
            <button type="button" className="secondary-button" onClick={copyToken}>Copy token</button>
          </> : invite ? <>
            <label>Invite code<input autoComplete="off" maxLength={256} required value={code} onChange={e => setCode(e.target.value)} /></label>
            <label>Workspace name<input required maxLength={120} value={name} onChange={e => setName(e.target.value)} /></label>
          </> : (
          <input
            id="access-token"
            aria-label="Access token"
            type="password"
            value={token}
            onChange={(event) => setToken(event.target.value)}
            autoComplete="off"
            autoFocus={!desktop || Boolean(start.server)}
            spellCheck={false}
            placeholder="Paste your token"
            aria-describedby={error ? "token-error" : undefined}
            disabled={submitting}
          />
          )}
          <label className="remember"><input type="checkbox" checked={remember} onChange={e => setRemember(e.target.checked)} />Keep me signed in on this device</label>
          <p className="server-hint">{desktop
            ? "Anyone using this computer account can reopen your workspace after the app closes."
            : "Anyone using this browser profile can reopen your workspace after the tab closes."}</p>
          {error && (
            <p id="token-error" role="alert">
              {error}
            </p>
          )}
          <button
            type="submit"
            className="primary-button"
            disabled={(!invite && !token.trim()) || submitting}
          >
            {submitting ? "Verifying…" : issued ? "I have saved it" : invite ? "Redeem invite" : "Continue"}
          </button>
        </form>
        {returnTo && !issued && <a className="text-link" href="#/">Back to {returnTo}</a>}
      </section>
    </main>
  );
}
