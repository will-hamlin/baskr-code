import type { BackendLabel as Label } from "../../types";

const styles: Record<Label, string> = {
  ANSWERS: "bg-emerald-500/20 text-emerald-300 ring-emerald-500/40",
  EXTENDS: "bg-sky-500/20 text-sky-300 ring-sky-500/40",
  CONTRADICTS: "bg-amber-500/20 text-amber-300 ring-amber-500/40",
  BACKGROUND: "bg-slate-500/20 text-slate-300 ring-slate-500/40",
};

interface LabelBadgeProps {
  label: Label;
}

export default function LabelBadge({ label }: LabelBadgeProps) {
  return (
    <span
      className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${styles[label]}`}
    >
      {label}
    </span>
  );
}
