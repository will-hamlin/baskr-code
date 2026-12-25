import { expect, it } from "vitest";
import { emptyReason, type Check } from "./Monitoring";

const check = (id: string, extra: Partial<Check>): Check => ({
  id,
  status: "ok",
  explanation: "",
  remedy: "",
  ...extra,
});
it("shows the scheduled first check", () => {
  expect(
    emptyReason([check("scheduler", { next_run: "2026-09-01T00:00:00Z" })]),
  ).toContain("next run at");
});
it("reports screened papers without matches", () => {
  expect(emptyReason([check("counts", { fetched: 12, flagged: 0 })])).toContain(
    "Checked 12 new papers",
  );
});
it("shows the failure and remedy before counts", () => {
  expect(
    emptyReason([
      check("classification", {
        status: "error",
        explanation: "Out of credit.",
        remedy: "Add credit.",
      }),
    ]),
  ).toBe("Out of credit. Add credit.");
});
