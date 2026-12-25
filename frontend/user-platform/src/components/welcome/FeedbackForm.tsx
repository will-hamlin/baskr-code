import { useEffect, useState } from 'react';
import { getRelevanceFeedback, putRelevanceFeedback, type Relevance } from '../../api';

export default function FeedbackForm({ paperId, onSaved }: { paperId: string; onSaved?: () => void }) {
  const [relevance, setRelevance] = useState<Relevance>('uncertain');
  const [reason, setReason] = useState('');
  const [state, setState] = useState<'loading' | 'ready' | 'saving' | 'saved' | 'error'>('loading');
  useEffect(() => {
    let active = true;
    getRelevanceFeedback(paperId).then(({ feedback }) => {
      if (!active) return;
      if (feedback) { setRelevance(feedback.relevance); setReason(feedback.reason); }
      setState('ready');
    }).catch(() => { if (active) setState('error'); });
    return () => { active = false; };
  }, [paperId]);
  return <form className="flex w-full flex-col gap-2 text-left text-sm" onSubmit={async (event) => {
    event.preventDefault();
    setState('saving');
    try { await putRelevanceFeedback(paperId, relevance, reason.trim()); setState('saved'); onSaved?.(); }
    catch { setState('error'); }
  }}>
    <label className="flex flex-col gap-1">Relevance to your research
      <select aria-label="Relevance" className="border border-muted-border bg-bg p-2" value={relevance}
        disabled={state === 'loading' || state === 'saving'} onChange={e => { setRelevance(e.target.value as Relevance); setState('ready'); }}>
        <option value="relevant">Useful</option><option value="irrelevant">Not relevant</option><option value="uncertain">Uncertain</option>
      </select>
    </label>
    <label className="flex flex-col gap-1">Why? (optional)
      <textarea aria-label="Feedback reason" className="border border-muted-border bg-bg p-2" rows={3} maxLength={3000}
        value={reason} disabled={state === 'loading' || state === 'saving'}
        onChange={e => { setReason(e.target.value); setState('ready'); }} />
    </label>
    <button type="submit" className="border border-muted-border px-3 py-2 disabled:opacity-40"
      disabled={state === 'loading' || state === 'saving'}>Save feedback</button>
    <span role="status">{state === 'saving' ? 'Saving feedback?' : state === 'saved' ? 'Feedback saved.' : state === 'error' ? 'Feedback could not be loaded or saved. Please retry.' : state === 'loading' ? 'Loading feedback…' : ''}</span>
  </form>;
}
