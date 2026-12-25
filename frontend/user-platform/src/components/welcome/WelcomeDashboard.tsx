// Welcome / home screen (handoff "Main Welcome Screen").
// Greets the user, then surfaces newly-relevant papers grouped by the
// relationship they have to the lab's work, one accent colour per column.
import { useEffect, useState } from "react";
import { getAllFlaggedEntries, getDigest, getDigestHistory } from "../../api";
import { useAuth } from "../../auth";
import type { DigestEntry } from "../../types";
import TopNav from "./TopNav";
import PaperCardGrid from "./PaperCardGrid";
import PaperTable from "./PaperTable";

const MAX_CARDS = 4;

export default function WelcomeDashboard() {
  const { session } = useAuth();
  const displayName = session.tenant.name.split(/\s+/)[0];
  const [cards, setCards] = useState<DigestEntry[]>([]);
  const [loadingCards, setLoadingCards] = useState(true);
  const [allEntries, setAllEntries] = useState<DigestEntry[]>([]);
  const [loadingTable, setLoadingTable] = useState(true);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const history = await getDigestHistory();
        if (history.length === 0) {
          if (!cancelled) setCards([]);
          return;
        }
        // history is newest-first; take the latest digest's top hits. Skip
        // "Related work" (BACKGROUND) — this row is meant to highlight papers
        // with a real signal, not merely-related background.
        const entries = await getDigest(history[0].date);
        const top = [...entries]
          .filter((e) => e.classification.label !== "NOT_RELEVANT")
          .sort((a, b) => b.classification.confidence - a.classification.confidence)
          .slice(0, MAX_CARDS);
        if (!cancelled) setCards(top);
      } catch {
        if (!cancelled) setCards([]);
      } finally {
        if (!cancelled) setLoadingCards(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const entries = await getAllFlaggedEntries();
        if (!cancelled) setAllEntries(entries);
      } catch {
        if (!cancelled) setAllEntries([]);
      } finally {
        if (!cancelled) setLoadingTable(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="flex h-screen flex-col">
      <TopNav active="dashboard" />

      <main className="lc-scroll flex flex-1 flex-col items-center overflow-y-auto px-[72px] pb-20 pt-16">
        {/* Greeting — first beat of the page-load sequence (cards follow). */}
        <div className="baskr-rise mb-[52px] w-full text-center">
          <h1 className="font-sans text-[44px] font-semibold leading-[1.25] tracking-[-0.015em] text-primary-text">
            Welcome back {displayName}!
          </h1>
          <p className="font-sans text-[44px] font-semibold leading-[1.25] tracking-[-0.015em] text-primary-text">
            The world's been busy:
          </p>
        </div>

        {loadingCards ? (
          <p className="font-sans text-[16px] text-muted-text">Loading the latest…</p>
        ) : cards.length === 0 ? (
          <p className="font-sans text-[16px] text-muted-text">
            No recent papers to show yet.
          </p>
        ) : (
          <PaperCardGrid entries={cards} />
        )}

        {/* Full flagged queue — everything Baskr has surfaced, browsable below
            the curated top picks above. */}
        <div className="mt-16 w-full max-w-[1080px]">
          <h2 className="mb-1 font-sans text-[22px] font-semibold tracking-[-0.01em] text-primary-text">
            All flagged papers
          </h2>
          <p className="mb-6 font-sans text-[14px] leading-[1.6] text-muted-text">
            Every paper Baskr has surfaced for your lab, across all digests.
          </p>
          <PaperTable
            entries={allEntries}
            loading={loadingTable}
            dateColumnLabel="Date flagged"
            emptyMessage="No flagged papers yet."
          />
        </div>
      </main>
    </div>
  );
}
