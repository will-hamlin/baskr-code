import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { request } from "../../api";
import DigestSettings from "./DigestSettings";

vi.mock("../../api", () => ({request: vi.fn()}));
afterEach(cleanup);
it("explains unavailable mail", async () => {
  vi.mocked(request).mockResolvedValue({unavailable:"SMTP is missing"});
  render(<DigestSettings/>);
  expect(await screen.findByText(/SMTP is missing/)).toBeTruthy();
});
it.each([true,false])("gates test delivery on verified=%s", async verified => {
  vi.mocked(request).mockResolvedValue({verified, address:"reader@example.org", enabled:false,
    frequency:"daily", weekday:0, hour:9, timezone:"UTC", send_empty:false, labels:[]});
  render(<DigestSettings/>);
  const test = await screen.findByRole("button",{name:"Send test digest"});
  expect((test as HTMLButtonElement).disabled).toBe(!verified);
});
