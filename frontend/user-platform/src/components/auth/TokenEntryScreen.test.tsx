import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { hydrateClientConfig, saveServerProfile, setActiveServer, type BaskrDesktopBridge } from "../../clientConfig";
import TokenEntryScreen, { type ServerActions } from "./TokenEntryScreen";

const link = "baskr://connect?server=https%3A%2F%2Flab.example.org&invite=pilot-code";
const info = {
  service: "baskr", protocol_version: 1, server_name: "Protein Lab", version: "1.4.0", auth_mode: "token_and_invite",
  invites_enabled: true, embedding_provider: "openai", classification_provider: "anthropic", classification_model: "haiku",
};
const onSubmit = vi.fn(async () => {});
const actions = {
  hasSavedSignIn: vi.fn<ServerActions["hasSavedSignIn"]>(), openSaved: vi.fn<ServerActions["openSaved"]>(),
  openLocal: vi.fn<ServerActions["openLocal"]>(), forget: vi.fn<ServerActions["forget"]>(),
};
const serverField = () => screen.getByLabelText("Server URL or connection link");
const show = () => render(<TokenEntryScreen onSubmit={onSubmit} actions={actions} />);
const signInWith = (token: string) => {
  fireEvent.change(screen.getByLabelText("Access token"), { target: { value: token } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
};
const serve = (body: object, health: object = { status: "ok" }) =>
  vi.mocked(fetch).mockImplementation(async input =>
    Response.json(String(input).endsWith("/api/health") ? health : body));

beforeEach(async () => {
  window.location.hash = "";
  localStorage.clear();
  await hydrateClientConfig();
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({})));
  onSubmit.mockResolvedValue(undefined);
  actions.hasSavedSignIn.mockResolvedValue(false);
  actions.openSaved.mockResolvedValue(undefined);
  actions.openLocal.mockResolvedValue(undefined);
});
afterEach(() => {
  delete window.baskrDesktop;
  localStorage.clear();
  window.location.hash = "";
});

it("signs in to this site's server when no address is entered", async () => {
  show();
  expect(serverField()).toHaveValue("");
  expect(screen.getByRole("button", { name: "This site's server" })).toHaveAttribute("aria-pressed", "true");
  signInWith("  secret  ");
  await waitFor(() => expect(onSubmit).toHaveBeenCalledWith("secret", false, { url: "", name: undefined }));
});

it("signs in to the address that was entered, under its tested name", async () => {
  serve(info);
  show();
  fireEvent.change(serverField(), { target: { value: "https://lab.example.org/" } });
  fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
  const card = await screen.findByRole("status", { name: "Server status" });
  for (const text of ["Protein Lab", "1.4.0", "openai", "anthropic, haiku", "Healthy"])
    expect(within(card).getByText(text)).toBeInTheDocument();
  signInWith("secret");
  await waitFor(() => expect(onSubmit).toHaveBeenCalledWith("secret", false, { url: "https://lab.example.org", name: "Protein Lab" }));
});

it("does not reuse a tested name for a different address", async () => {
  serve(info);
  show();
  fireEvent.change(serverField(), { target: { value: "https://lab.example.org" } });
  fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
  await screen.findByRole("status", { name: "Server status" });
  fireEvent.change(serverField(), { target: { value: "https://other.example.org" } });
  expect(screen.queryByRole("status", { name: "Server status" })).not.toBeInTheDocument();
  signInWith("secret");
  await waitFor(() => expect(onSubmit).toHaveBeenCalledWith("secret", false, { url: "https://other.example.org", name: undefined }));
});

it("clears an unsent token when the server changes", async () => {
  saveServerProfile({ id: "lab", name: "Lab", url: "https://lab.example.org" });
  show();
  const token = () => screen.getByLabelText("Access token");
  expect(token()).toHaveAttribute("autocomplete", "off");
  const type = (value: string) => fireEvent.change(token(), { target: { value } });
  type("site-secret");
  fireEvent.click(screen.getByRole("button", { name: "Lab" }));
  expect(token()).toHaveValue("");
  type("lab-secret");
  // Another spelling of the same origin is not a change of server.
  fireEvent.change(serverField(), { target: { value: "https://LAB.example.org/" } });
  expect(token()).toHaveValue("lab-secret");
  // An address on its way to being another one counts once it is complete.
  fireEvent.change(serverField(), { target: { value: "other" } });
  fireEvent.change(serverField(), { target: { value: "https://other.example.org" } });
  expect(token()).toHaveValue("");
  type("other-secret");
  fireEvent.change(serverField(), { target: { value: "" } });
  expect(token()).toHaveValue("");
  type("site-secret");
  fireEvent.change(serverField(), { target: { value: window.location.origin } });
  expect(token()).toHaveValue("site-secret");
});

it("drops an invite from another server and keeps one from the new link", () => {
  saveServerProfile({ id: "other", name: "Other", url: "https://other.example.org" });
  show();
  fireEvent.click(screen.getByRole("button", { name: "Have an invite code?" }));
  fireEvent.change(screen.getByLabelText("Invite code"), { target: { value: "site-code" } });
  fireEvent.change(screen.getByLabelText("Workspace name"), { target: { value: "Research" } });
  fireEvent.change(serverField(), { target: { value: link } });
  expect(screen.getByLabelText("Invite code")).toHaveValue("pilot-code");
  expect(screen.getByLabelText("Workspace name")).toHaveValue("");
  fireEvent.click(screen.getByRole("button", { name: "Other" }));
  expect(screen.queryByLabelText("Invite code")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Access token")).toHaveValue("");
  // A link without an invite does not bring the earlier code back.
  fireEvent.change(serverField(), { target: { value: "baskr://connect?server=https%3A%2F%2Flab.example.org" } });
  fireEvent.click(screen.getByRole("button", { name: "Have an invite code?" }));
  expect(screen.getByLabelText("Invite code")).toHaveValue("");
});

it("treats this site's own address as the default server", async () => {
  show();
  fireEvent.change(serverField(), { target: { value: window.location.origin } });
  signInWith("secret");
  await waitFor(() => expect(onSubmit).toHaveBeenCalledWith("secret", false, { url: "", name: undefined }));
});

it("rejects a bad address before sending the token", async () => {
  show();
  fireEvent.change(serverField(), { target: { value: "https://user:pw@lab.example.org" } });
  signInWith("secret");
  expect(await screen.findByRole("alert")).toHaveTextContent("username and password");
  expect(onSubmit).not.toHaveBeenCalled();
});

it("splits a pasted connection link and redeems on that server", async () => {
  vi.mocked(fetch).mockResolvedValue(Response.json({ token: "new-secret" }));
  show();
  fireEvent.change(serverField(), { target: { value: link } });
  expect(serverField()).toHaveValue("https://lab.example.org");
  expect(screen.getByLabelText("Invite code")).toHaveValue("pilot-code");
  fireEvent.change(screen.getByLabelText("Workspace name"), { target: { value: "Research" } });
  fireEvent.click(screen.getByRole("button", { name: "Redeem invite" }));
  expect(await screen.findByText("new-secret")).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith("https://lab.example.org/api/invites/redeem", expect.objectContaining({
    body: JSON.stringify({ code: "pilot-code", workspace_name: "Research" }),
  }));
  // The server is fixed once it has issued a token.
  expect(screen.queryByLabelText("Server URL or connection link")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "I have saved it" }));
  await waitFor(() => expect(onSubmit).toHaveBeenCalledWith("new-secret", false, { url: "https://lab.example.org", name: undefined }));
});

it("waits for a link typed by hand to be finished", () => {
  show();
  const typed = "baskr://connect?server=https://lab.example.org";
  fireEvent.change(serverField(), { target: { value: typed.slice(0, -4) + "x" } });
  fireEvent.change(serverField(), { target: { value: "baskr://connect?server=https://lab.e" } });
  fireEvent.change(serverField(), { target: { value: "https://lab.e" } });
  for (let end = 1; end <= typed.length; end++)
    fireEvent.change(serverField(), { target: { value: typed.slice(0, end) } });
  expect(serverField()).toHaveValue(typed);
  fireEvent.blur(serverField());
  expect(serverField()).toHaveValue("https://lab.example.org");
});

it("fills the form from a connect address and reports a bad one", () => {
  window.location.hash = "#/connect?server=https%3A%2F%2Flab.example.org&invite=pilot-code";
  const { unmount } = show();
  expect(serverField()).toHaveValue("https://lab.example.org");
  expect(screen.getByLabelText("Invite code")).toHaveValue("pilot-code");
  // Opening a link must not contact the server it names.
  expect(fetch).not.toHaveBeenCalled();
  unmount();
  window.location.hash = "#/connect?server=file%3A%2F%2F%2Fetc";
  show();
  expect(serverField()).toHaveValue("");
  expect(screen.getByRole("alert")).toHaveTextContent("https://");
});

it("keeps a site invite link on the site's own server", () => {
  const saved = saveServerProfile({ id: "lab", name: "Lab", url: "https://lab.example.org" });
  setActiveServer(saved.id);
  window.location.hash = "#/invite/site-code";
  show();
  expect(serverField()).toHaveValue("");
  expect(screen.getByLabelText("Invite code")).toHaveValue("site-code");
});

it("warns about plain HTTP outside localhost", () => {
  show();
  const warning = /Unencrypted HTTP sends tokens in plain text/;
  fireEvent.change(serverField(), { target: { value: "http://localhost:8000" } });
  expect(screen.queryByText(warning)).not.toBeInTheDocument();
  fireEvent.change(serverField(), { target: { value: "http://192.168.1.5:8000" } });
  expect(screen.getByText(warning)).toBeInTheDocument();
});

it("opens a server that needs no token", async () => {
  serve({ ...info, server_name: "", auth_mode: "local_open" });
  show();
  fireEvent.change(serverField(), { target: { value: "http://localhost:8000" } });
  fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
  fireEvent.click(await screen.findByRole("button", { name: "Open local workspace" }));
  await waitFor(() => expect(actions.openLocal).toHaveBeenCalledWith({ url: "http://localhost:8000", name: "" }));
});

it("explains a failed connection test", async () => {
  vi.mocked(fetch).mockRejectedValue(new TypeError("offline"));
  show();
  fireEvent.change(serverField(), { target: { value: "https://down.example.org" } });
  fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not reach that server");
});

it("switches between saved servers and offers a stored sign-in", async () => {
  saveServerProfile({ id: "lab", name: "Lab", url: "https://lab.example.org" });
  actions.hasSavedSignIn.mockImplementation(async url => url === "https://lab.example.org");
  actions.openSaved.mockRejectedValue(new Error("That saved sign-in is no longer accepted."));
  show();
  expect(screen.queryByRole("button", { name: "Use saved sign-in" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Lab" }));
  expect(serverField()).toHaveValue("https://lab.example.org");
  const resume = await screen.findByRole("button", { name: "Use saved sign-in" });
  actions.hasSavedSignIn.mockResolvedValue(false);
  fireEvent.click(resume);
  expect(await screen.findByRole("alert")).toHaveTextContent("no longer accepted");
  expect(actions.openSaved).toHaveBeenCalledWith({ url: "https://lab.example.org", name: undefined });
  expect(screen.queryByRole("button", { name: "Use saved sign-in" })).not.toBeInTheDocument();
  vi.spyOn(window, "confirm").mockReturnValue(true);
  fireEvent.click(screen.getByRole("button", { name: "Remove Lab" }));
  expect(actions.forget).toHaveBeenCalledWith("lab");
  expect(serverField()).toHaveValue("");
});

it("requires a server in the desktop app", async () => {
  window.baskrDesktop = { isDesktop: true } as BaskrDesktopBridge;
  show();
  expect(screen.queryByRole("button", { name: "This site's server" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Keep me signed in on this device")).toBeChecked();
  signInWith("secret");
  expect(await screen.findByRole("alert")).toHaveTextContent("Enter a baskr server URL.");
  expect(onSubmit).not.toHaveBeenCalled();
});
