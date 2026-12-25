import WorkspaceDelete from "./WorkspaceDelete";
import WorkspaceExport from "./WorkspaceExport";
import InstanceLinks from "../InstanceLinks";
import DigestSettings from "../components/settings/DigestSettings";
import { useState } from "react";
import SettingsView from "../components/settings/Settings";
import { request } from "../api";
import { useAuth } from "../auth";
import { buildConnectUri, isDesktopClient, isLoopbackHost, parseConnectionInput } from "../clientConfig";
import type { BackendLabel } from "../types";
import { dateText, errorText, labels, Status, useResource } from "./shared";
type Preferences = {
  vector_threshold: number;
  label_filter: BackendLabel[];
  discard_labels: BackendLabel[];
};
const loadPreferences = () => request<Preferences>("/api/settings/tenant");
export const accountPages: Record<string, string> = {
  account: "Account settings",
  instance: "Workspace settings",
  notifications: "Notifications",
  team: "Team & access",
};
export default function AccountPage({ page }: { page: string }) {
  const { session, localMode } = useAuth();
  return (
    <main id="main" tabIndex={-1} className="index-page settings-page">
      <div className="page-heading">
        <h1>{accountPages[page] ?? "Page not found"}</h1>
      </div>
      {page === "instance" ? (
        <>
          <PreferencesForm />
          <SourceInterests />
          {session.tenant.is_operator && <section><h2>Global defaults</h2><SettingsView /></section>}
        </>
      ) : page === "account" ? (
        <div className="member-list">
          <div>
            <span>Workspace</span>
            <strong>{session.tenant.name}</strong>
          </div>
          <div>
            <span>Workspace type</span>
            <span>{session.tenant.kind}</span>
          </div>
          {localMode && <div>
            <span>Access</span>
            <span>Local workspace (no sign-in)</span>
          </div>}
          <p className="table-foot">
            {localMode
              ? "Personal profile editing is not available yet."
              : "Access is managed through your workspace token. Personal profile editing is not available yet."}
          </p>
          <WorkspaceExport />
          <WorkspaceDelete name={session.tenant.name} />
          <InstanceLinks account />
        </div>
      ) : page === "notifications" ? (
        <DigestSettings />
      ) : page === "team" ? (
        <>
          <p>{session.tenant.name}</p>
          <p className="table-foot">
            Individual member accounts and team management are not available
            yet.
          </p>
          {session.tenant.is_operator && <OperatorInvites />}
        </>
      ) : (
        <a href="#/">Return to Research review</a>
      )}
    </main>
  );
}
type Invite = {
  id: number;
  note: string;
  expires_at: string;
  max_uses: number;
  uses: number;
  revoked: boolean;
  active: boolean;
};
type NewInvite = Pick<Invite, "id" | "note" | "expires_at" | "max_uses"> & { code: string; connect_uri: string };
const invitesPath = "/api/operator/invites";
const loadInvites = () => request<{ invites: Invite[] }>(invitesPath);

function inviteStatus(invite: Invite) {
  if (invite.revoked) return "Revoked";
  if (invite.uses >= invite.max_uses) return "Exhausted";
  return invite.active ? "Active" : "Expired";
}

function onlyWorksHere(connectUri: string) {
  try {
    return isLoopbackHost(new URL(parseConnectionInput(connectUri).serverUrl).hostname);
  } catch {
    return false;
  }
}

function OperatorInvites() {
  const { signOut } = useAuth();
  return (
    <section className="operator-invites" aria-labelledby="operator-invites-title">
      <h2 id="operator-invites-title">Invites & client connection links</h2>
      {signOut
        ? <InviteManager />
        : <p className="table-foot">
            This server runs without sign-in, so it has no invites. Turn on
            access tokens to invite other people.
          </p>}
    </section>
  );
}

function InviteManager() {
  const { activeServer } = useAuth();
  const resource = useResource(loadInvites);
  const [created, setCreated] = useState<{ code: string; uri: string }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await work();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy(false);
    }
  };
  const copy = async (value: string, done: string) => {
    setError("");
    try {
      await navigator.clipboard.writeText(value);
      setMessage(done);
    } catch {
      setError("Select and copy the text manually.");
    }
  };

  return <>
    <p>
      An invite lets someone create their own workspace on this server. The
      connection link opens the baskr app with the server and invite filled in.
    </p>
    <form className="settings-form" onSubmit={event => {
      event.preventDefault();
      const form = event.currentTarget;
      const values = new FormData(form);
      void run(async () => {
        const invite = await request<NewInvite>(invitesPath, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            note: String(values.get("note")).trim(),
            expires_days: Number(values.get("expires_days")),
            max_uses: Number(values.get("max_uses")),
          }),
        });
        const origin = activeServer?.url || (isDesktopClient() ? "" : window.location.origin);
        setCreated({
          code: invite.code,
          uri: invite.connect_uri || (origin ? buildConnectUri(origin, invite.code) : ""),
        });
        form.reset();
        resource.reload();
      });
    }}>
      <label htmlFor="invite-note">Note</label>
      <input id="invite-note" name="note" maxLength={200} disabled={busy} />
      <div className="invite-limits">
        <div>
          <label htmlFor="invite-days">Expires in (days)</label>
          <input id="invite-days" name="expires_days" type="number" required min={1} max={365} step={1} defaultValue={7} disabled={busy} />
        </div>
        <div>
          <label htmlFor="invite-uses">Max uses</label>
          <input id="invite-uses" name="max_uses" type="number" required min={1} max={100} step={1} defaultValue={1} disabled={busy} />
        </div>
      </div>
      <button className="primary-button" disabled={busy}>Create invite</button>
    </form>
    {created && <div className="invite-created">
      <h3>New invite</h3>
      <p>Copy the code or link now. They are not shown again.</p>
      <dl>
        <dt>Invite code</dt>
        <dd><code>{created.code}</code>
          <button type="button" className="text-button" onClick={() => copy(created.code, "Invite code copied.")}>Copy code</button></dd>
        {created.uri && <>
          <dt>Connection link</dt>
          <dd><code>{created.uri}</code>
            <button type="button" className="text-button" onClick={() => copy(created.uri, "Connection link copied.")}>Copy link</button></dd>
        </>}
      </dl>
      {onlyWorksHere(created.uri) && <p className="server-warning" role="note">
        This link uses a local address, so it only works on the computer that runs the server.
      </p>}
    </div>}
    {error && <p role="alert">{error}</p>}
    <p role="status">{message}</p>
    <Status {...resource} retry={resource.reload} />
    {resource.data && (resource.data.invites.length === 0
      ? <p className="table-foot">No invites yet.</p>
      : <ul className="invite-list" aria-label="Invites">
          {resource.data.invites.map(invite => {
            const status = inviteStatus(invite);
            const label = invite.note || `Invite ${invite.id}`;
            return <li key={invite.id}>
              <strong>{label}</strong>
              <span>{invite.uses} / {invite.max_uses} uses</span>
              <span>Expires {dateText(invite.expires_at)}</span>
              <span className="invite-status" data-status={status}>{status}</span>
              {status === "Active" && <button type="button" className="text-button" aria-label={`Revoke ${label}`} disabled={busy}
                onClick={() => run(async () => {
                  await request(`${invitesPath}/${invite.id}/revoke`, { method: "POST" });
                  resource.reload();
                })}>Revoke</button>}
            </li>;
          })}
        </ul>)}
  </>;
}

function PreferencesForm() {
  const resource = useResource(loadPreferences);
  const [draft, setDraft] = useState<Preferences>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const value = draft ?? resource.data;
  const update = (patch: Partial<Preferences>) => {
    if (value) setDraft({ ...value, ...patch });
    setMessage("");
  };
  return (
    <>
      <Status {...resource} retry={resource.reload} />
      {value && (
        <form
          className="settings-form"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setError("");
            setMessage("");
            try {
              const saved = await request<Preferences>("/api/settings/tenant", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(value),
              });
              setDraft(saved);
              setMessage("Workspace settings saved.");
            } catch (err) {
              setError(errorText(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          <p>
            Screening preferences apply to this workspace. Source schedules are
            managed centrally.
          </p>
          <label htmlFor="threshold">Minimum relevance (0–1)</label>
          <input
            id="threshold"
            disabled={busy}
            type="number"
            required
            min={0}
            max={1}
            step={0.01}
            value={value.vector_threshold}
            onChange={(e) =>
              update({ vector_threshold: Number(e.target.value) })
            }
          />
          <p className="table-foot">
            Applies to future screening; existing evidence stays unchanged.
          </p>
          {(["label_filter", "discard_labels"] as const).map((field) => (
            <fieldset key={field} disabled={busy}>
              <legend>
                {field === "label_filter"
                  ? "Show these flags in Research review"
                  : "Discard these flags during screening"}
              </legend>
              {Object.entries(labels).map(([key, label]) => (
                <label className="check-label" key={key}>
                  <input
                    type="checkbox"
                    checked={value[field].includes(key as BackendLabel)}
                    onChange={(e) =>
                      update({
                        [field]: e.target.checked
                          ? [...value[field], key as BackendLabel]
                          : value[field].filter((v) => v !== key),
                      })
                    }
                  />
                  {label}
                </label>
              ))}
            </fieldset>
          ))}
          {error && <p role="alert">{error}</p>}
          <p role="status">{message}</p>
          <button className="primary-button" disabled={busy}>
            {busy ? "Saving…" : "Save changes"}
          </button>
        </form>
      )}
    </>
  );
}

type Interests = {criteria: Record<string, string[]> | null};
const sourcesPath = "/api/first-session/sources";
const loadInterests = () => request<Interests>(sourcesPath);

function SourceInterests() {
  const resource = useResource(loadInterests);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  if (!resource.data) return <Status {...resource} retry={resource.reload} />;
  return <form className="settings-form" onSubmit={async event => {
    event.preventDefault();
    const criteria: Record<string, string[]> = {};
    for (const [source, input] of new FormData(event.currentTarget)) {
      const values = String(input).split("\n").map(value => value.trim()).filter(Boolean);
      if (values.length) criteria[source] = values;
    }
    setBusy(true);
    try {
      await request(sourcesPath, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({criteria: Object.keys(criteria).length ? criteria : null}) });
      setMessage("Source interests saved.");
    } catch (error) {
      setMessage(errorText(error));
    } finally {
      setBusy(false);
    }
  }}>
    <h2>Monitoring interests</h2>
    <p>Enter one criterion per line, up to 12 total. Blank fields use the global defaults.</p>
    {Object.entries({arxiv: "arXiv categories", pubmed: "PubMed queries", jstage: "J-STAGE journal codes"})
      .map(([source, label]) => <label key={source}>{label}
        <textarea name={source} defaultValue={resource.data?.criteria?.[source]?.join("\n")} />
      </label>)}
    <button disabled={busy}>Save source interests</button>
    <p role="status">{message}</p>
  </form>;
}
