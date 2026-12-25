import { beforeEach, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import LabContextPage from "./LabContextPage";
import { addContextText, extractContextFromPdf, getContext } from "../../api";

vi.mock("../welcome/TopNav", () => ({ default: () => null }));
vi.mock("../../api", () => ({
  addContextText: vi.fn(), extractContextFromPdf: vi.fn(),
  getContext: vi.fn(), deleteContext: vi.fn(),
}));

beforeEach(() => {
  vi.mocked(getContext).mockResolvedValue({ items: [] });
  vi.mocked(extractContextFromPdf).mockResolvedValue({ items: [{ type: "finding", text: "Lab finding" }] });
});

it("keeps PDF context initialization and saves the extracted items", async () => {
  const { container } = render(<LabContextPage />);
  await screen.findByText(/Nothing saved yet/);
  fireEvent.click(screen.getByRole("button", { name: "Context Addition" }));
  const input = container.querySelector('input[type="file"]')!;
  expect(input).toHaveAttribute("accept", "application/pdf,.pdf");
  const file = new File(["%PDF-fixture"], "lab.pdf", { type: "application/pdf" });
  fireEvent.change(input, { target: { files: [file] } });
  expect(screen.getByText("lab.pdf")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Save context" }));
  await waitFor(() => expect(addContextText).toHaveBeenCalledWith("Lab finding", "finding"));
  expect(extractContextFromPdf).toHaveBeenCalledWith(file);
});

it("rejects unsupported file selection with a visible explanation", async () => {
  const { container } = render(<LabContextPage />);
  await screen.findByText(/Nothing saved yet/);
  fireEvent.click(screen.getByRole("button", { name: "Context Addition" }));
  fireEvent.change(container.querySelector('input[type="file"]')!, {
    target: { files: [new File(["notes"], "notes.docx")] },
  });
  expect(screen.getByText(/Please choose PDF files/)).toBeInTheDocument();
  expect(screen.queryByText("notes.docx")).not.toBeInTheDocument();
  expect(extractContextFromPdf).not.toHaveBeenCalled();
});
