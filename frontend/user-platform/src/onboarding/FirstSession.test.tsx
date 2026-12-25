import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { RunResult } from "./FirstSession";

it("distinguishes an unavailable source from zero matches", () => {
  const { rerender } = render(<RunResult report={{ status: "searching" }} />);
  expect(screen.getByText("searching")).toBeTruthy();
  rerender(
    <RunResult
      report={{
        status: "complete",
        recalled: 0,
        failures: [{ step: "source_unreachable" }],
      }}
    />,
  );
  expect(screen.getByText("OpenAlex could not be reached.")).toBeTruthy();
  rerender(
    <RunResult
      report={{
        status: "complete",
        recalled: 12,
        screened: 10,
        flagged: 0,
        discarded: 10,
        already_seen: 2,
        errors: 0,
      }}
    />,
  );
  expect(
    screen.getByText(/12 retrieved.*2 already seen.*10 screened/),
  ).toBeTruthy();
  expect(screen.queryByText("OpenAlex could not be reached.")).toBeNull();
});
import { fireEvent } from "@testing-library/react";
import { vi } from "vitest";
import FirstSession from "./FirstSession";
import * as api from "../api";

it("guides an empty workspace to its first match", async () => {
  const settings = {
    sources_enabled: ["pubmed" as const],
    source_options: {},
    vector_threshold: 0.35,
    poll_interval_seconds: 3600,
    label_filter: [],
    discard_labels: [],
  };
  vi.spyOn(api, "getContext").mockResolvedValue({ items: [] });
  vi.spyOn(api, "getSettings").mockResolvedValue(settings);
  const globalPut = vi.spyOn(api, "putSettings").mockResolvedValue(settings);
  const requests = vi.spyOn(api, "request").mockImplementation(async (path) => {
    if (path.includes("/context/text")) return { id: "item" };
    if (path.endsWith("/sources")) return {criteria: null, sources_enabled: ["pubmed"]};
    if (path.includes("/criteria/")) return { pubmed: ["kelp"] };
    if (path.endsWith("/item")) return { id: "run" };
    return {
      status: "complete",
      top_paper: {
        id: "p",
        title: "Kelp recovery",
        label: "ANSWERS",
        reason: "Measures recruitment.",
        matched_context: [{ id: "item", text: "What affects kelp?" }],
      },
    };
  });
  try {
    render(<FirstSession tenant="kelp-lab" />);
    fireEvent.change(await screen.findByLabelText("Research question"), {
      target: { value: "What affects kelp?" },
    });
    fireEvent.click(screen.getByText("Choose sources"));
    fireEvent.change(await screen.findByLabelText("pubmed criteria"), {
      target: { value: "kelp recruitment" },
    });
    fireEvent.click(screen.getByText("Search prior work"));
    expect(await screen.findByText("Kelp recovery")).toBeTruthy();
    expect(screen.getByText("Measures recruitment.")).toBeTruthy();
    expect(screen.getByText("What affects kelp?")).toBeTruthy();
    expect(globalPut).not.toHaveBeenCalled();
    expect(requests).toHaveBeenCalledWith("/api/first-session/sources", {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ criteria: { pubmed: ["kelp recruitment"] } }),
    });
  } finally {
    vi.restoreAllMocks();
  }
});

it.each(["javascript:invalid", "data:text/plain,test", "vbscript:invalid", "JaVaScRiPt:invalid", " \tjavascript:invalid", "\u0000https://example.org", "//example.org", "/paper", "mailto:operator@example.org", "https://example.org/paper"])("validates the onboarding paper link %j", url => {
  const paper = { id: "paper", title: "Paper", url } as NonNullable<React.ComponentProps<typeof RunResult>["report"]["top_paper"]>;
  render(<RunResult report={{ status: "complete", top_paper: paper }} />);
  const link = screen.queryByRole("link", { name: "Read paper" });
  if (url === "https://example.org/paper") expect(link?.getAttribute("href")).toBe(url);
  else expect(link).toBeNull();
});

it("opens on a new server even if another one with the same tenant id is done", async () => {
  localStorage.setItem("first-session:http://127.0.0.1:8000:server-operator", "1");
  vi.spyOn(api, "getContext").mockResolvedValue({ items: [] });
  const { rerender } = render(<FirstSession key="a" tenant="server-operator" server="http://127.0.0.1:8000" />);
  await vi.waitFor(() => expect(api.getContext).toHaveBeenCalled());
  expect(screen.queryByRole("textbox")).toBeNull();
  rerender(<FirstSession key="b" tenant="server-operator" server="http://127.0.0.1:8001" />);
  expect(await screen.findByRole("textbox")).toBeTruthy();
});
