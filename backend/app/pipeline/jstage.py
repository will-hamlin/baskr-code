"""Opt-in, journal-scoped J-STAGE metadata adapter (no bulk/full-text harvest)."""
import asyncio
import hashlib
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from ..models import Paper, Source
from .sources import PaperSource, _http_get

NS = {"a": "http://www.w3.org/2005/Atom", "p": "http://prismstandard.org/namespaces/basic/2.0/",
      "s": "http://a9.com/-/spec/opensearch/1.1/"}


class JStageSource(PaperSource):
    name = Source.JSTAGE
    endpoint = "https://api.jstage.jst.go.jp/searchapi/do"

    def __init__(self, journals: list[str], max_pages=10):
        if not journals or len(journals) > 5:
            raise ValueError("J-STAGE pilot requires 1–5 journal codes in source_options.jstage")
        self.journals, self.max_pages = journals, max_pages

    @staticmethod
    def parse(xml: str) -> tuple[list[Paper], int, int]:
        root = ET.fromstring(xml)
        if root.tag != "{http://www.w3.org/2005/Atom}feed":
            raise ValueError("Invalid J-STAGE response")
        if root.findtext("a:result/a:status", namespaces=NS) != "0":
            raise ValueError("J-STAGE returned an API error")
        total = int(root.findtext("s:totalResults", "0", NS))
        entries = root.findall("a:entry", NS)
        papers = []
        for entry in entries:
            def text(path):
                return entry.findtext(path, "", NS).strip()
            language = "ja" if text("a:article_title/a:ja") else "en"
            title = text(f"a:article_title/a:{language}") or text("a:title")
            if not title:
                continue
            doi = text("p:doi") or None
            url = text(f"a:article_link/a:{language}") or text("a:id") or None
            papers.append(Paper(
                id=hashlib.sha256(f"jstage:{doi or url or title}".encode()).hexdigest()[:32],
                title=title, source=Source.JSTAGE, doi=doi, url=url, language=language,
                authors=[node.text.strip() for node in entry.findall(f"a:author/a:{language}/a:name", NS) if node.text],
                # API documents year only, not a publication date or abstract.
                # Do not fabricate Jan 1 or treat Atom updated as publication.
            ))
        return papers, total, len(entries)

    async def fetch(self, since: datetime | None) -> list[Paper]:
        year = (since or datetime.now(timezone.utc)).year
        results = {}
        requests = 0
        for journal in self.journals:
            start = 1
            for _ in range(self.max_pages):
                if requests:
                    await asyncio.sleep(1)
                response = await _http_get(self.endpoint, params={
                    "service": "3", "cdjournal": journal, "pubyearfrom": str(year),
                    "pubyearto": str(datetime.now(timezone.utc).year), "start": str(start), "count": "100",
                })
                requests += 1
                papers, total, count = self.parse(response.text)
                results.update((p.dedup_key(), p) for p in papers)
                if start + count > total:
                    break
                if count == 0:
                    raise RuntimeError("J-STAGE pagination made no progress")
                start += count
            else:
                raise RuntimeError("J-STAGE pilot page cap reached; narrow the journal scope")
        return list(results.values())
