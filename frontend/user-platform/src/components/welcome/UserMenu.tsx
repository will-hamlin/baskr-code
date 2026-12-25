// User icon + dropdown in the top nav's far right corner.
import { useEffect, useRef, useState } from "react";
import { useAuth } from "../../auth";
import SettingsModal from "../settings/SettingsModal";

function UserIcon() {
  return (
    <svg
      width="18"
      height="18"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="12" cy="8" r="4" />
      <path d="M4 20c0-3.7 3.6-6 8-6s8 2.3 8 6" />
    </svg>
  );
}

export default function UserMenu() {
  const { session, signOut } = useAuth();
  const [open, setOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onClick = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener("mousedown", onClick);
    return () => window.removeEventListener("mousedown", onClick);
  }, [open]);

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-label="User menu"
        aria-expanded={open}
        className={`flex h-9 w-9 items-center justify-center rounded-full border transition-colors duration-150 ${
          open
            ? "border-white/40 bg-white/[0.08] text-primary-text"
            : "border-white/20 bg-white/[0.02] text-muted-text hover:border-white/40 hover:text-primary-text"
        }`}
      >
        <UserIcon />
      </button>

      {open && (
        <div className="absolute right-0 top-[calc(100%+8px)] z-30 w-56 overflow-hidden rounded-[12px] border border-white/15 bg-bg shadow-[0_16px_40px_rgba(0,0,0,0.5)]">
          <div className="border-b border-divider px-4 py-3">
            <p className="font-sans text-[14px] font-medium text-primary-text">
              {session.tenant.name}
            </p>
          </div>
          {session.tenant.is_operator && <button
            type="button"
            onClick={() => {
              setOpen(false);
              setSettingsOpen(true);
            }}
            className="block w-full px-4 py-[10px] text-left font-sans text-[13.5px] text-muted-text transition-colors hover:bg-surface-hover hover:text-primary-text"
          >
            Configure
          </button>}
          {signOut && (<button
            type="button"
            onClick={signOut}
            className="block w-full border-t border-divider px-4 py-[10px] text-left font-sans text-[13.5px] text-muted-text transition-colors hover:bg-surface-hover hover:text-primary-text"
          >
            Sign out
          </button>)}
        </div>
      )}

      {settingsOpen && (
        <SettingsModal onClose={() => setSettingsOpen(false)} />
      )}
    </div>
  );
}
