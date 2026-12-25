import { apiFetch, isDesktopClient, openExternalLink } from "./clientConfig";
import { externalUrl } from "./externalUrl";
import { useEffect, useState } from "react";

type Instance = {
  privacy_url: string;
  terms_url: string;
  operator_name: string;
  operator_contact: string;
  source_url: string;
  version: string;
  commit: string;
};

function link(url: string, label: string) {
  const href = externalUrl(url);
  if (href) return <a href={href} onClick={event => {
    if (!isDesktopClient()) return;
    event.preventDefault();
    openExternalLink(href);
  }}>{label}</a>;
}

export default function InstanceLinks({ account = false }: { account?: boolean }) {
  const [info, setInfo] = useState<Instance>();
  useEffect(() => {
    const controller = new AbortController();
    apiFetch("/api/workspace/instance", { signal: controller.signal })
      .then(response => response.ok ? response.json() : undefined)
      .then(setInfo)
      .catch(() => {});
    return () => controller.abort();
  }, []);
  if (!info) return null;
  return <>
    {info.operator_name && <span>{info.operator_name}</span>}
    {info.operator_contact && <span>{info.operator_contact}</span>}
    {link(info.privacy_url, "Privacy")}
    {link(info.terms_url, "Terms")}
    {account && <footer>baskr {info.version} {info.commit} {link(info.source_url, "Source code")}</footer>}
  </>;
}
