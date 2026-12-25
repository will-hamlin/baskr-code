import { useEffect, useRef, useState } from "react";
import { useOnboarding } from "./OnboardingContext";

interface Rect {
  top: number;
  left: number;
  width: number;
  height: number;
}

function measure(el: Element): Rect {
  const r = el.getBoundingClientRect();
  return { top: r.top, left: r.left, width: r.width, height: r.height };
}

const PAD = 8;
const TOOLTIP_WIDTH = 360;

// Full-screen tour overlay: dims everything except a cutout around the
// current step's target element (found live via its data-tour selector, so
// it tracks the real DOM — no separate positioning data to keep in sync).
// The cutout has no covering panel, so clicks reach the real element
// underneath (needed for the "try uploading a PDF" step).
export default function Spotlight() {
  const {
    active,
    step,
    stepIndex,
    totalSteps,
    isFirst,
    isLast,
    next,
    back,
    skip,
  } = useOnboarding();
  const [rect, setRect] = useState<Rect | null>(null);
  const scrolledFor = useRef<string | null>(null);

  useEffect(() => {
    if (!active || !step) {
      setRect(null);
      return;
    }
    let frame: number;
    const tick = () => {
      const el = document.querySelector(step.target);
      if (el) {
        if (scrolledFor.current !== step.id) {
          scrolledFor.current = step.id;
          el.scrollIntoView({
            behavior: "smooth",
            block: "center",
            inline: "nearest",
          });
        }
        const nextRect = measure(el);
        setRect((prev) =>
          prev &&
          prev.top === nextRect.top &&
          prev.left === nextRect.left &&
          prev.width === nextRect.width &&
          prev.height === nextRect.height
            ? prev
            : nextRect,
        );
      } else {
        setRect(null);
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [active, step]);

  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "Escape") skip();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, skip]);

  if (!active || !step) return null;

  const hole = rect
    ? {
        top: Math.max(rect.top - PAD, 0),
        left: Math.max(rect.left - PAD, 0),
        width: rect.width + PAD * 2,
        height: rect.height + PAD * 2,
      }
    : null;

  const viewportW = window.innerWidth;
  const viewportH = window.innerHeight;
  const placeBelow = hole ? hole.top + hole.height + 220 < viewportH : true;
  const tooltipLeft = hole
    ? Math.min(
        Math.max(hole.left, 16),
        Math.max(viewportW - TOOLTIP_WIDTH - 16, 16),
      )
    : viewportW / 2 - TOOLTIP_WIDTH / 2;
  const tooltipTop = !hole
    ? viewportH / 2 - 120
    : placeBelow
      ? hole.top + hole.height + 16
      : undefined;
  const tooltipBottom = hole && !placeBelow ? viewportH - hole.top + 16 : undefined;

  return (
    <div className="tour-root" role="dialog" aria-modal="true" aria-label="Product tour">
      {hole ? (
        <>
          <div
            className="tour-dim"
            style={{ top: 0, left: 0, right: 0, height: hole.top }}
          />
          <div
            className="tour-dim"
            style={{
              top: hole.top + hole.height,
              left: 0,
              right: 0,
              bottom: 0,
            }}
          />
          <div
            className="tour-dim"
            style={{ top: hole.top, left: 0, width: hole.left, height: hole.height }}
          />
          <div
            className="tour-dim"
            style={{
              top: hole.top,
              left: hole.left + hole.width,
              right: 0,
              height: hole.height,
            }}
          />
          <div
            className="tour-ring"
            style={{
              top: hole.top,
              left: hole.left,
              width: hole.width,
              height: hole.height,
            }}
          />
        </>
      ) : (
        <div className="tour-dim" style={{ top: 0, left: 0, right: 0, bottom: 0 }} />
      )}
      <div
        className="tour-card"
        style={{
          left: tooltipLeft,
          top: tooltipTop,
          bottom: tooltipBottom,
          width: TOOLTIP_WIDTH,
        }}
      >
        <p className="tour-progress">
          Step {stepIndex + 1} of {totalSteps}
        </p>
        <h2>{step.title}</h2>
        <p>{step.description}</p>
        <div className="tour-actions">
          <button className="text-button" onClick={skip}>
            Skip tour
          </button>
          <div className="tour-nav-buttons">
            {!isFirst && (
              <button className="secondary-button" onClick={back}>
                Back
              </button>
            )}
            <button className="primary-button" onClick={next}>
              {isLast ? "Done" : "Next"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
