import { useEffect, useState } from "react";

export function relativeTime(date: Date, now = Date.now()): string {
  const elapsed = Math.max(0, now - date.getTime());
  if (!Number.isFinite(elapsed)) return "—";
  const minutes = Math.floor(elapsed / 60_000);
  if (minutes === 0) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

export function RelativeTime({ date }: { date?: Date | null }) {
  const [, refresh] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => refresh((tick) => tick + 1), 30_000);
    return () => window.clearInterval(timer);
  }, []);
  if (!date || !Number.isFinite(date.getTime())) return <>—</>;
  return (
    <time dateTime={date.toISOString()} title={date.toLocaleString()}>
      {relativeTime(date)}
    </time>
  );
}
