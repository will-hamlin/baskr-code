"""Portable saved-paper exports; no third-party account permissions required."""
import hashlib
from html import escape
import io
import json
import re
from urllib.parse import urlsplit
import zipfile

from .models import FlaggedPaper


def markdown_text(value: str) -> str:
    # Escape raw HTML and Markdown punctuation from untrusted provider text.
    return re.sub(r'([\\`*_{}\[\]()#+.!|>~-])', r'\\\1', escape(value))


def markdown(paper: FlaggedPaper) -> str:
    fields = [f'# {markdown_text(paper.title)}',
              '; '.join(markdown_text(a) for a in paper.authors),
              f'Source: {paper.source.value}', f'DOI: {markdown_text(paper.doi or "Not supplied")}',
              f'Flagged: {paper.flagged_at.isoformat()}',
              '## Screening assessment',
              f'{paper.label.value} — {markdown_text(paper.reason)}',
              'This is a screening assessment, not a verified scientific conclusion.',
              '## Abstract' + (' (machine-generated summary)' if paper.abstract_synthetic else ''),
              markdown_text(paper.abstract or 'No abstract supplied.')]
    if paper.url:
        try:
            url = urlsplit(paper.url)
            if url.scheme == 'https' and url.hostname and not url.username:
                fields.append('Source URL: ' + markdown_text(paper.url))
        except ValueError:
            pass
    return '\n\n'.join(fields) + '\n'


def csl(paper: FlaggedPaper) -> dict:
    record = {'id': paper.id, 'type': 'article-journal', 'title': paper.title,
              'author': [{'literal': name} for name in paper.authors],
              'note': f'baskr screening: {paper.label.value}. {paper.reason}'}
    if paper.doi:
        record['DOI'] = paper.doi
    # Do not export a synthetic summary as a publisher abstract.
    if paper.abstract and not paper.abstract_synthetic:
        record['abstract'] = paper.abstract
    if paper.published_at:
        date = paper.published_at
        record['issued'] = {'date-parts': [[date.year, date.month, date.day]]}
    return record


def export(papers: list[FlaggedPaper], format: str) -> tuple[bytes, str, str]:
    records = json.dumps([csl(p) for p in papers], ensure_ascii=False, indent=2).encode()
    if format == 'csl-json':
        return records, 'application/json', 'baskr-library.json'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr('references.json', records)
        bundle.writestr('README.md', '# baskr saved research\n\nImport the Markdown files into your notes tool.\nNo attachments or private research context are included.\n')
        for paper in papers:
            filename = hashlib.sha256(paper.id.encode()).hexdigest()[:24]
            bundle.writestr(f'papers/{filename}.md', markdown(paper))
    return buffer.getvalue(), 'application/zip', 'baskr-notes.zip'
