import { useEffect, useRef, useState } from "react";
import { isDesktopClient } from "../clientConfig";
import TokenEntryScreen, { type TokenEntryScreenProps } from "../components/auth/TokenEntryScreen";
import Landing from "./Landing";
import { SIGN_IN_HASH } from "./links";

/** The connect screen. It may carry `?server=...&invite=...`. */
export const CONNECT_HASH = "#/connect";
export const wantsConnect = (hash: string) => /^#\/connect(\?|$)/.test(hash);

/** Addresses that only make sense before sign-in. */
export const isEntryRoute = (hash: string) =>
  hash === SIGN_IN_HASH || hash.startsWith("#/invite/") || wantsConnect(hash);

/** Any app route (`#/something`) goes to the sign-in screen, so deep links such
 * as an invite link are never swallowed by the landing page. A bare address or
 * an in-page anchor (`#how`) stays on the landing page. */
export const wantsSignIn = (hash: string) => /^#\/[^?]/.test(hash);

/** Someone who was signed in and is not any more belongs on the sign-in
 * screen, not the landing page. Deep links keep their address. */
export function showSignIn() {
  if (!wantsSignIn(window.location.hash)) window.location.hash = SIGN_IN_HASH;
}

/** What a visitor without a session sees: the landing page, or sign-in. The
 * desktop app is already installed, so it never shows the landing page. */
export default function SignedOut(props: Omit<TokenEntryScreenProps, "onIssued">) {
  const [hash, setHash] = useState(() => window.location.hash);
  const signIn = isDesktopClient() || wantsSignIn(hash);
  // A newly issued token is shown once. Until it is saved, a new address, such
  // as a second connection link, must not replace the screen that shows it.
  const issued = useRef(false);

  useEffect(() => {
    const changed = () => {
      if (issued.current) return;
      const next = window.location.hash;
      if (signIn !== (isDesktopClient() || wantsSignIn(next))) window.scrollTo?.(0, 0);
      setHash(next);
    };
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, [signIn]);

  if (signIn) return <TokenEntryScreen key={hash} {...props} onIssued={() => { issued.current = true; }} />;
  return <Landing />;
}
