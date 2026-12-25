import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import PaperTable from "./components/welcome/PaperTable";
import { languageName } from "./languages";
import type { DigestEntry } from "./types";

vi.mock("./components/welcome/PaperExpandModal", () => ({ default: () => null }));

function entry(title: string, language: string | null, label = "ANSWERS"): DigestEntry {
  return { date: "2026-09-06", paper: { source: "arxiv", source_id: title, uid: title, title, language,
    abstract: "", authors: [], doi: null, url: null, journal: null, published: null, categories: [] },
    classification: { label, reason: "r", keyword: null, matched_item_id: null, confidence: .5 } } as DigestEntry;
}

describe("paper languages", () => {
  it("filters known and unknown languages while preserving label filtering", () => {
    render(<PaperTable entries={[entry("French result", "fr"), entry("English result", "en"), entry("Old result", null)]} loading={false} />);
    fireEvent.change(screen.getByLabelText("Filter by language"), { target: { value: "fr" } });
    expect(screen.getByText("French result")).toBeInTheDocument();
    expect(screen.queryByText("English result")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Filter by language"), { target: { value: "unknown" } });
    expect(screen.getByText("Old result")).toBeInTheDocument();
    expect(screen.queryByText("French result")).not.toBeInTheDocument();
  });
  it("uses readable language names and unknown fallback", () => {
    expect(languageName("fr")).toBe("French");
    expect(languageName(null)).toBe("Unknown language");
  });
});
