import { externalUrl } from "./externalUrl";
export type Disclosure = {
  local_mode: boolean;
  acknowledged: boolean;
  embedding_provider: string;
  classification_provider: string;
  operator_name: string;
  operator_contact: string;
  privacy_url: string;
  terms_url: string;
};

export function confirmDisclosure(info: Disclosure): Promise<boolean> {
  const dialog = document.createElement("dialog");
  dialog.setAttribute("aria-label", "Before you share research context");
  const message = document.createElement("p");
  message.textContent = "This server stores your research context and compares papers with it. " +
    "Your text goes to " + info.embedding_provider + " for embeddings and " +
    info.classification_provider + " for classification. Uploaded PDFs are processed temporarily. " +
    "Extracted text may go to the classification provider and saved context stays in your workspace. " +
    "Backfill can send search terms derived from your context to OpenAlex.";
  dialog.append(message);
  for (const [label, url] of [["Export my workspace", "#/account?control=export"], ["Delete my workspace", "#/account?control=delete"], ["Privacy", externalUrl(info.privacy_url)], ["Terms", externalUrl(info.terms_url)]]) {
    if (!url || !label) continue;
    const link = document.createElement("a");
    link.href = url;
    link.textContent = label;
    if (url.startsWith("#/account?control=")) {
      link.onclick = () => dialog.close("cancel");
    } else {
      link.target = "_blank";
    }
    link.rel = "noopener";
    dialog.append(link, " ");
  }
  const operator = document.createElement("p");
  operator.textContent = [info.operator_name, info.operator_contact].filter(Boolean).join(" · ");
  dialog.append(operator);
  for (const [label, value] of [["Cancel", "cancel"], ["Acknowledge and continue", "ack"]]) {
    const button = document.createElement("button");
    button.textContent = label;
    button.onclick = () => dialog.close(value);
    dialog.append(button);
  }
  document.body.append(dialog);
  return new Promise(resolve => {
    dialog.onclose = () => {
      dialog.remove();
      resolve(dialog.returnValue === "ack");
    };
    dialog.showModal();
  });
}
