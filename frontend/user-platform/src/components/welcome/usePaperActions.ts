// Server-acknowledged paper actions. No cross-workspace localStorage state.
import { useEffect, useRef, useState } from 'react';
import { dismissPaper, getArchive, restorePaper, savePaper } from '../../api';
import type { DigestEntry } from '../../types';

export function paperKey(entry: DigestEntry): string {
  return entry.paper.uid ?? entry.paper.source_id;
}

export function usePaperActions() {
  const [saved, setSaved] = useState<Set<string>>(new Set());
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const [pending, setPending] = useState<Set<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(new Set<string>());
  const savedDuringLoad = useRef(new Set<string>());
  useEffect(() => {
    let active = true;
    getArchive().then(({ items }) => { if (active) setSaved(new Set([...items.map(p => p.id), ...savedDuringLoad.current])); })
      .catch(() => { if (active) setError('Saved status could not be loaded.'); });
    return () => { active = false; };
  }, []);
  async function action(entry: DigestEntry, kind: 'save' | 'dismiss' | 'restore'): Promise<boolean> {
    const id = paperKey(entry);
    if (inFlight.current.has(id)) return false;
    if (kind === 'save' && saved.has(id)) return true;
    inFlight.current.add(id); setPending(new Set(inFlight.current)); setError(null);
    try {
      await ({ save: savePaper, dismiss: dismissPaper, restore: restorePaper }[kind])(id);
      if (kind === 'save') {
        savedDuringLoad.current.add(id);
        setSaved(prev => new Set(prev).add(id));
      } else {
        setDismissed(prev => { const next = new Set(prev); if (kind === 'dismiss') next.add(id); else next.delete(id); return next; });
      }
      return true;
    } catch {
      setError(`Could not ${kind} this paper. Please retry.`); return false;
    } finally { inFlight.current.delete(id); setPending(new Set(inFlight.current)); }
  }
  return { saved, dismissed, pending, error,
    toggleSave: (e: DigestEntry) => action(e, 'save'),
    dismiss: (e: DigestEntry) => action(e, 'dismiss'),
    restore: (e: DigestEntry) => action(e, 'restore') };
}
