import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { relativeTime, RelativeTime } from "./RelativeTime";

afterEach(() => vi.useRealTimers());

it.each([
  [0, "just now"],
  [59_999, "just now"],
  [60_000, "1m ago"],
  [720_000, "12m ago"],
  [3_600_000, "1h ago"],
  [86_400_000, "1d ago"],
  [-60_000, "just now"],
])("formats an elapsed age of %i ms", (age, expected) => {
  expect(relativeTime(new Date(0), age)).toBe(expected);
});

it("updates relative age without reloading and clears its timer on unmount", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-09-08T12:00:00Z"));
  const view = render(<RelativeTime date={new Date("2026-09-08T11:48:00Z")} />);
  expect(screen.getByText("12m ago")).toHaveAttribute(
    "datetime",
    "2026-09-08T11:48:00.000Z",
  );
  act(() => vi.advanceTimersByTime(60_000));
  expect(screen.getByText("13m ago")).toBeInTheDocument();
  view.unmount();
  expect(vi.getTimerCount()).toBe(0);
});

it("handles missing and invalid refresh times", () => {
  const view = render(<RelativeTime />);
  expect(screen.getByText("—")).toBeInTheDocument();
  view.rerender(<RelativeTime date={new Date("invalid")} />);
  expect(screen.getByText("—")).toBeInTheDocument();
});
