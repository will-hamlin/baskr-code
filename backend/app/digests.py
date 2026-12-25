"""Tenant-scoped, bounded digest previews. Delivery is an explicit operator action."""
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from html import escape
from urllib.parse import urlsplit

import httpx

from .storage import store


def safe_link(value: str | None) -> str:
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme == "https" and parsed.hostname and not parsed.username else ""
    except ValueError:
        return ""


async def preview(tenant_id: str, days: int = 1, *, now: datetime | None = None, start=None, labels=None, app_url=None) -> dict:
    if days not in (1, 7):
        raise ValueError("Digest period must be 1 or 7 days")
    end = now or datetime.now(timezone.utc)
    start = start or end - timedelta(days=days)
    rows = await store.list_digest_papers(tenant_id, start, end, limit=51, labels=labels)
    papers = rows[:50]
    subject = f"baskr — {'Daily' if days == 1 else 'Weekly'} research digest"
    subject += f" | {len(papers)}{'+' if len(rows) > 50 else ''} papers"
    if papers:
        subject += " | " + " ".join(papers[0].title.split())[:100]
    lines = [subject, f"{start.date()} to {end.date()} (UTC)", ""]
    html = ['<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head>',
            '<body style="max-width:42em;margin:auto;padding:1em;font:16px/1.5 sans-serif;overflow-wrap:anywhere">',
            f"<h1>{escape(subject)}</h1>"]
    for p in papers:
        title, reason = p.title[:500], p.reason[:1200]
        link = safe_link(p.url)
        lines.extend([f"[{p.label.value}] {title}", reason, link, ""])
        html.append(f"<h2>{escape(p.label.value)}: {escape(title)}</h2><p>{escape(reason)}</p>")
        details = [f"Source: {p.source.value}", *(f"Matched context: {item.text[:500]}" for item in p.matched_context)]
        lines.extend(details)
        html.extend(f"<p>{escape(detail)}</p>" for detail in details)
        if app_url:
            lines.append(app_url)
            html.append(f'<p><a href="{escape(app_url, quote=True)}">Open workspace feed</a></p>')
        if link:
            html.append(f'<p><a href="{escape(link, quote=True)}">Read paper</a></p>')
    if not papers:
        lines.append("No new papers in this period.")
        html.append("<p>No new papers in this period.</p>")
    if len(rows) > 50:
        lines.append("Showing the newest 50 papers. Open baskr for the full feed.")
        html.append("<p>Showing the newest 50 papers. Open baskr for the full feed.</p>")
    plain = "\n".join(lines)
    # Slack plain_text disables mrkdwn, link expansion and mention interpretation.
    slack_text = plain[:2800] + ("\n[Open baskr for the complete digest.]" if len(plain) > 2800 else "")
    return {"subject": subject, "text": plain, "html": "\n".join([*html, "</body></html>"]),
            "count": len(papers), "truncated": len(rows) > 50,
            "start": start.isoformat(), "end": end.isoformat(),
            "slack": {"blocks": [{"type": "section", "text": {"type": "plain_text", "text": slack_text}}]}}


def email_message(digest: dict, sender: str, recipient: str) -> EmailMessage:
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, recipient, digest["subject"]
    message.set_content(digest["text"])
    message.add_alternative(digest["html"], subtype="html")
    return message


async def send_slack_once(digest: dict, webhook: str) -> None:
    """No retry: a timeout can mean Slack already accepted the message."""
    parsed = urlsplit(webhook)
    if parsed.scheme != "https" or parsed.netloc != "hooks.slack.com" or not parsed.path.startswith("/services/"):
        raise ValueError("Expected a Slack incoming webhook")
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        try:
            response = await client.post(webhook, json=digest["slack"])
            response.raise_for_status()
        except httpx.HTTPError:
            raise RuntimeError("Slack delivery could not be confirmed") from None
