// Saved Papers — the user's own curated archive, mirroring the dashboard's
// layout (top card highlight + full table below) but fed from /api/papers/archive
// instead of the incoming flagged queue.
import { useEffect, useState } from "react";
import { getAllSavedEntries } from "../../api";
import type { DigestEntry } from "../../types";
import TopNav from "../welcome/TopNav";
import PaperCardGrid from "../welcome/PaperCardGrid";
import PaperTable from "../welcome/PaperTable";

const MAX_CARDS = 4;

export default function SavedPapersPage() {
  const [entries, setEntries] = useState<DigestEntry[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const saved = await getAllSavedEntries();
        if (!cancelled) setEntries(saved);
      } catch {
        if (!cancelled) setEntries([]);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const recent = entries.slice(0, MAX_CARDS);

  return (
    <div className="flex h-screen flex-col">
      <TopNav active="saved" />

      <main className="lc-scroll flex flex-1 flex-col items-center overflow-y-auto px-[72px] pb-20 pt-16">
        <div className="baskr-rise mb-[52px] w-full text-center">
          <h1 className="font-sans text-[44px] font-semibold leading-[1.25] tracking-[-0.015em] text-primary-text">
            Saved Papers
          </h1>
          <p className="font-sans text-[44px] font-semibold leading-[1.25] tracking-[-0.015em] text-primary-text">
            Your lab's own archive:
          </p>
        </div>

        {loading ? (
          <p className="font-sans text-[16px] text-muted-text">Loading your saves…</p>
        ) : recent.length === 0 ? (
          <p className="font-sans text-[16px] text-muted-text">
            Nothing saved yet — bookmark a paper from the dashboard to build
            your archive.
          </p>
        ) : (
          <PaperCardGrid entries={recent} />
        )}

        <div className="mt-16 w-full max-w-[1080px]">
          <h2 className="mb-1 font-sans text-[22px] font-semibold tracking-[-0.01em] text-primary-text">
            All saved papers
          </h2>
          <p className="mb-6 font-sans text-[14px] leading-[1.6] text-muted-text">
            Every paper you've saved to your lab's archive.
          </p>
          <PaperTable
            entries={entries}
            loading={loading}
            dateColumnLabel="Date saved"
            emptyMessage="No saved papers yet."
          />
        </div>
      </main>
    </div>
  );
}
