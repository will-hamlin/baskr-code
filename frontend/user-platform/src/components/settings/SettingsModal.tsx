// Rudimentary settings overlay reached from the top-nav user menu. Wraps the
// existing dev-shell Settings panel (same fields, same API calls) in a modal
// frame so the new design pages don't need a whole settings route yet.
import { useEffect } from "react";
import SettingsView from "./Settings";

export default function SettingsModal({ onClose }: { onClose: () => void }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/60 px-6 py-16 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-2xl rounded-[14px] border border-divider bg-bg p-8 shadow-[0_24px_60px_rgba(0,0,0,0.55)]"
      >
        <div className="mb-6 flex items-center justify-between">
          <h1 className="font-sans text-[22px] font-semibold tracking-[-0.01em] text-primary-text">
            Settings
          </h1>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close settings"
            className="flex h-8 w-8 items-center justify-center rounded-[8px] text-[18px] leading-none text-faint-text transition-colors hover:bg-surface-hover hover:text-primary-text"
          >
            ×
          </button>
        </div>
        <SettingsView />
      </div>
    </div>
  );
}
