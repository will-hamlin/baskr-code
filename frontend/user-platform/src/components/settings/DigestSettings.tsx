import { useEffect, useState } from "react";
import { request } from "../../api";

type Prefs = {
  address: string; verified: boolean; enabled: boolean; frequency: string;
  hour: number; weekday: number; timezone: string; send_empty: boolean; labels: string[];
  unavailable: string | null; last: { attempted_at: string; status: string; error?: string } | null;
};
const path = "/api/digests/";
const labels = ["ANSWERS", "EXTENDS", "CONTRADICTS", "BACKGROUND"];
const weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

export default function DigestSettings() {
  const [saved, setSaved] = useState<Prefs>();
  const [prefs, setPrefs] = useState<Prefs>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [preview, setPreview] = useState("");
  function apply(p: Prefs) { setSaved(p); setPrefs(p); }
  useEffect(() => { request<Prefs>(path+"preferences").then(apply).catch(e => setNotice(e.message)); }, []);
  function edit(changes: Partial<Prefs>) { setPrefs(p => p && ({...p, ...changes})); setPreview(""); }
  async function action(name: string) {
    setBusy(true); setNotice("");
    try {
      if (name === "save") {
        apply(await request<Prefs>(path+"preferences", {method:"PUT", headers:{"Content-Type":"application/json"}, body:JSON.stringify(prefs)}));
        setNotice("Preferences saved.");
      } else if (name === "refresh") {
        apply(await request<Prefs>(path+"preferences"));
      } else if (name === "next") {
        setPreview((await request<{text:string}>(path+name)).text);
      } else {
        await request(path+name, {method:"POST"});
        setNotice(name === "verify" ? "Check your inbox for the confirmation link." : "Test digest sent.");
      }
    } catch (err) { setNotice(err instanceof Error ? err.message : "Request failed."); }
    finally { setBusy(false); }
  }
  const dirty = JSON.stringify(saved) !== JSON.stringify(prefs);
  return <section className="mt-8 space-y-3 border-t border-divider pt-5">
    <h2 className="text-lg font-semibold">Email digest</h2>
    <p role="status">{notice || (!prefs && "Loading digest settings?")}</p>
    {prefs && (prefs.unavailable ? <p>Email digests are unavailable. {prefs.unavailable}</p> :
    <fieldset disabled={busy} className="grid gap-3 text-sm [&_input]:border [&_select]:border [&_button]:underline">
      <label>Delivery address <input type="email" value={prefs.address} onChange={e=>edit({address:e.target.value,verified:false,enabled:false})}/></label>
      <span>{prefs.verified ? "Verified" : "Unverified"}</span>
      <button disabled={dirty || !prefs.address || prefs.verified} onClick={()=>action("verify")}>Send confirmation link</button>
      <button disabled={dirty} onClick={()=>action("refresh")}>Refresh verification status</button>
      <label><input type="checkbox" disabled={!prefs.verified} checked={prefs.enabled} onChange={e=>edit({enabled:e.target.checked})}/> Enable email digest</label>
      <label>Frequency <select value={prefs.frequency} onChange={e=>edit({frequency:e.target.value})}><option value="daily">Daily</option><option value="weekly">Weekly</option></select></label>
      {prefs.frequency==="weekly" && <label>Day <select value={prefs.weekday} onChange={e=>edit({weekday:Number(e.target.value)})}>{weekdays.map((day,i)=><option key={day} value={i}>{day}</option>)}</select></label>}
      <label>Hour <select value={prefs.hour} onChange={e=>edit({hour:Number(e.target.value)})}>{Array.from({length:24},(_,i)=><option key={i} value={i}>{i}:00</option>)}</select></label>
      <label>Time zone <input value={prefs.timezone} onChange={e=>edit({timezone:e.target.value})}/></label>
      <fieldset><legend>Include labels</legend>{labels.map(label=><label key={label} className="mr-2"><input type="checkbox" checked={prefs.labels.includes(label)} onChange={e=>edit({labels:e.target.checked?[...prefs.labels,label]:prefs.labels.filter(l=>l!==label)})}/>{label}</label>)}</fieldset>
      <label><input type="checkbox" checked={prefs.send_empty} onChange={e=>edit({send_empty:e.target.checked})}/> Send when there are no papers</label>
      <button disabled={!dirty} onClick={()=>action("save")}>Save digest preferences</button>
      <button disabled={dirty} onClick={()=>action("next")}>Preview next digest</button>
      <button disabled={dirty || !prefs.verified} onClick={()=>action("test")}>Send test digest</button>
      <p>{prefs.last ? "Last delivery attempt: "+new Date(prefs.last.attempted_at).toLocaleString()+" ? "+prefs.last.status : "No delivery attempts yet."}</p>
      {prefs.last?.error && <p>{prefs.last.error}</p>}
      {preview && <pre className="whitespace-pre-wrap">{preview}</pre>}
    </fieldset>)}
  </section>;
}
