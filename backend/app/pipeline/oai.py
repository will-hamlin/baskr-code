"""Bounded OAI-PMH Dublin Core harvesting for opt-in regional repositories."""
import asyncio
import hashlib
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from ..config import get_config
from ..languages import normalize_language
from ..models import Paper, Source
from .sources import PaperSource, _http_get, _parse_dt

NS = {"o": "http://www.openarchives.org/OAI/2.0/", "dc": "http://purl.org/dc/elements/1.1/"}


class IncompleteHarvest(RuntimeError):
    """A source did not complete its window; do not advance the watermark."""


def clean(text):
    return " ".join(re.sub(r"<[^>]*>", " ", html.unescape(text)).split())


class OaiPmhSource(PaperSource):
    def __init__(self, name: Source, endpoint: str, *, set_spec=None, max_pages=100, delay=1.0):
        if urlparse(endpoint).scheme != "https" or not urlparse(endpoint).hostname:
            raise ValueError("Configure a valid HTTPS OAI-PMH endpoint before enabling this source")
        self.name, self.endpoint, self.set_spec = name, endpoint, set_spec
        self.max_pages, self.delay = max_pages, delay

    def parse(self, xml: str) -> tuple[list[Paper], str | None]:
        root = ET.fromstring(xml)
        if root.tag != "{http://www.openarchives.org/OAI/2.0/}OAI-PMH":
            raise IncompleteHarvest("Expected an OAI-PMH response")
        error = root.find("o:error", NS)
        if error is not None:
            if error.get("code") == "noRecordsMatch":
                return [], None
            raise IncompleteHarvest(f"OAI error: {error.get('code')}")
        papers = []
        for record in root.findall("o:ListRecords/o:record", NS):
            header = record.find("o:header", NS)
            if header is None or header.get("status") == "deleted":
                continue
            def values(field):
                return [clean("".join(node.itertext())) for node in record.findall(f"o:metadata//dc:{field}", NS)]
            titles = values("title")
            if not titles or not titles[0]:
                continue
            identifiers = values("identifier")
            doi = next((m.group(0).rstrip(".,;") for value in identifiers
                        if (m := re.search(r"10\.\d{4,9}/\S+", value))), None)
            urls = [u for u in identifiers if urlparse(u).scheme in ("http", "https")]
            language = next((code for value in values("language") if (code := normalize_language(value))), None)
            identifier = header.findtext("o:identifier", default="", namespaces=NS)
            stable = doi.lower() if doi else identifier or titles[0]
            papers.append(Paper(
                id=hashlib.sha256(f"{self.name.value}:{stable}".encode()).hexdigest()[:32],
                title=titles[0], abstract="\n".join(filter(None, values("description"))) or None,
                authors=values("creator"), source=self.name, doi=doi, language=language,
                published_at=next((dt for value in values("date") if (dt := _parse_dt(value))), None),
                url=urls[0] if urls else (f"https://doi.org/{doi}" if doi else None),
            ))
        token = root.findtext("o:ListRecords/o:resumptionToken", namespaces=NS)
        return papers, token.strip() if token and token.strip() else None

    async def fetch(self, since: datetime | None) -> list[Paper]:
        start = since or datetime.now(timezone.utc) - timedelta(days=1)
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        params = {"verb": "ListRecords", "metadataPrefix": "oai_dc",
                  "from": start.astimezone(timezone.utc).strftime("%Y-%m-%d"),
                  "until": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
        if self.set_spec:
            params["set"] = self.set_spec
        papers, seen_tokens = {}, set()
        for page in range(self.max_pages):
            if page:
                await asyncio.sleep(self.delay)
            response = await _http_get(self.endpoint, params=params)
            batch, token = self.parse(response.text)
            papers.update((p.dedup_key(), p) for p in batch)
            if not token:
                return list(papers.values())
            if token in seen_tokens:
                raise IncompleteHarvest("Repeated OAI resumption token")
            seen_tokens.add(token)
            # resumptionToken is exclusive: no metadataPrefix/from/until/set.
            params = {"verb": "ListRecords", "resumptionToken": token}
        raise IncompleteHarvest("OAI page budget reached; narrow the collection/window")


class HalSource(OaiPmhSource):
    def __init__(self):
        super().__init__(Source.HAL, "https://api.archives-ouvertes.fr/oai/hal/")


class ScieloSource(OaiPmhSource):
    def __init__(self):
        super().__init__(Source.SCIELO, get_config().scielo_oai_endpoint)
