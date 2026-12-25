import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { TOUR_STEPS } from "./tour";
import type { DemoStage, TourStep } from "./tour";

const SEEN_KEY_PREFIX = "baskr:onboarding-seen:";

const routeHash: Record<TourStep["route"], string> = {
  new: "#/",
  saved: "#/saved",
  "lab-context": "#/lab-context",
};

function currentRoute(): string {
  return window.location.hash.replace(/^#\//, "").split("?")[0] || "new";
}

interface OnboardingContextValue {
  active: boolean;
  step: TourStep | null;
  stepIndex: number;
  totalSteps: number;
  demoStage: DemoStage;
  isFirst: boolean;
  isLast: boolean;
  start: () => void;
  next: () => void;
  back: () => void;
  skip: () => void;
}

const OnboardingContext = createContext<OnboardingContextValue | null>(null);

export function OnboardingProvider({
  tenantId,
  autoLaunch = true,
  children,
}: {
  tenantId: string;
  autoLaunch?: boolean;
  children: ReactNode;
}) {
  const seenKey = `${SEEN_KEY_PREFIX}${tenantId}`;
  const [active, setActive] = useState(false);
  const [stepIndex, setStepIndex] = useState(0);
  // Set right before we change the hash ourselves so the "did the user
  // navigate away" listener below can tell its own navigation apart from a
  // real one — otherwise the hashchange it's listening for can fire (and be
  // read) before this component re-renders with the new step, misreading
  // our own step transition as the user leaving.
  const programmaticNav = useRef(false);

  const goTo = useCallback((index: number) => {
    const step = TOUR_STEPS[index];
    if (!step) return;
    setStepIndex(index);
    if (currentRoute() !== step.route) {
      programmaticNav.current = true;
      window.location.hash = routeHash[step.route];
    }
  }, []);

  const markSeen = useCallback(() => {
    try {
      window.localStorage.setItem(seenKey, "1");
    } catch {
      /* Private browsing / storage disabled — tour just won't remember. */
    }
  }, [seenKey]);

  const start = useCallback(() => {
    setActive(true);
    goTo(0);
  }, [goTo]);

  const end = useCallback(() => {
    setActive(false);
    setStepIndex(0);
    markSeen();
  }, [markSeen]);

  const next = useCallback(() => {
    if (stepIndex >= TOUR_STEPS.length - 1) {
      end();
    } else {
      goTo(stepIndex + 1);
    }
  }, [stepIndex, goTo, end]);

  const back = useCallback(() => {
    if (stepIndex > 0) goTo(stepIndex - 1);
  }, [stepIndex, goTo]);

  // Auto-launch once per tenant. A short delay lets the page's own first
  // render settle before the overlay grabs focus.
  useEffect(() => {
    let seen = true;
    try {
      seen = window.localStorage.getItem(seenKey) === "1";
    } catch {
      seen = false;
    }
    if (!autoLaunch || seen) return;
    const timer = window.setTimeout(() => start(), 600);
    return () => window.clearTimeout(timer);
    // Only re-run if the tenant changes — starting the tour itself must not
    // retrigger this effect.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tenantId, seenKey]);

  // If the user navigates away from the tour's current page on their own
  // (clicking a nav link, going back, etc.), don't fight them — end the
  // tour rather than yanking them back to where the step expects them.
  useEffect(() => {
    if (!active) return;
    const onHashChange = () => {
      if (programmaticNav.current) {
        programmaticNav.current = false;
        return;
      }
      end();
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, [active, end]);

  const step = active ? TOUR_STEPS[stepIndex] : null;
  const value = useMemo<OnboardingContextValue>(
    () => ({
      active,
      step,
      stepIndex,
      totalSteps: TOUR_STEPS.length,
      demoStage: step?.demoStage ?? "hidden",
      isFirst: stepIndex === 0,
      isLast: stepIndex === TOUR_STEPS.length - 1,
      start,
      next,
      back,
      skip: end,
    }),
    [active, step, stepIndex, start, next, back, end],
  );

  return (
    <OnboardingContext.Provider value={value}>
      {children}
    </OnboardingContext.Provider>
  );
}

export function useOnboarding(): OnboardingContextValue {
  const value = useContext(OnboardingContext);
  if (!value)
    throw new Error("useOnboarding must be used inside OnboardingProvider");
  return value;
}

export function TourMenuButton() {
  const { start } = useOnboarding();
  return (
    <button
      className="text-button"
      onClick={(e) => {
        start();
        e.currentTarget.closest("details")?.removeAttribute("open");
      }}
    >
      Take the tour
    </button>
  );
}
