"""Offline reference-manager exports become bibliographic context, never findings."""
import hashlib
import json
import re

from pydantic import BaseModel, Field

from .models import ContextItem, ContextType


class LibraryUpload(BaseModel):
    format: str = Field(pattern=r"^(ris|csl-json)$")
    content: str = Field(min_length=1, max_length=1_000_000)


def _ris(content: str) -> list[dict]:
    records, record, previous = [], None, None
    for line in content.lstrip('\ufeff').splitlines():
        match = re.match(r'^([A-Z0-9]{2})  - ?(.*)$', line)
        if match:
            tag, value = match.groups()
            if tag == 'TY':
                if record is not None:
                    raise ValueError('RIS record missing ER terminator')
                record = {}
                record_size = 0
            elif tag == 'ER':
                if record is None:
                    raise ValueError('RIS terminator without a record')
                records.append({k: [' '.join(parts) for parts in fields]
                                for k, fields in record.items()})
                record, previous = None, None
                if len(records) > 100:
                    raise ValueError('Import at most 100 references at a time')
                continue
            elif record is None:
                raise ValueError('RIS record must start with TY')
            field_limit = {'TI': 2000, 'T1': 2000}.get(tag, 15000)
            field_size = len(value)
            fragments = [value]
            record.setdefault(tag, []).append(fragments)
            if tag in ('AU', 'A1') and len(record[tag]) > 300:
                raise ValueError('Reference fields exceed supported limits')
            previous = tag
        elif line.strip():
            if record is None or previous is None:
                raise ValueError('Unrecognized RIS content')
            fragment = line.strip()
            field_size += 1 + len(fragment)
            fragments.append(fragment)
        else:
            continue
        record_size += len(line) + 1
        if field_size > field_limit or record_size > 100_000:
            raise ValueError('Reference fields exceed supported limits')
    if record is not None:
        raise ValueError('RIS record missing ER terminator')
    return [{'title': (r.get('TI') or r.get('T1') or [''])[0],
             'DOI': (r.get('DO') or [''])[0],
             'abstract': (r.get('AB') or r.get('N2') or [''])[0],
             'author': [{'literal': a} for a in r.get('AU', r.get('A1', []))]}
            for r in records]


def parse(upload: LibraryUpload, tenant_id: str) -> list[ContextItem]:
    if len(upload.content.encode('utf-8')) > 1_000_000:
        raise ValueError('Export exceeds 1 MB')
    try:
        records = _ris(upload.content) if upload.format == 'ris' else json.loads(upload.content)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError('Invalid library export') from exc
    if not isinstance(records, list) or not 1 <= len(records) <= 100:
        raise ValueError('Import between 1 and 100 references')
    items = {}
    for row in records:
        if not isinstance(row, dict) or not isinstance(row.get('title'), str) or not row['title'].strip():
            raise ValueError('Every reference needs a title')
        title = ' '.join(row['title'].split())
        doi = str(row.get('DOI') or '').strip().lower()
        doi = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', doi)
        authors = row.get('author') or []
        if not isinstance(authors, list) or not all(isinstance(a, dict) for a in authors):
            raise ValueError('CSL authors must be objects')
        names = [' '.join(str(a.get(k) or '') for k in ('given', 'family')).strip()
                 or str(a.get('literal') or '') for a in authors]
        abstract = str(row.get('abstract') or '')
        if len(title) > 2000 or len(abstract) > 15000 or len(names) > 300:
            raise ValueError('Reference fields exceed supported limits')
        text = f'Library reference: {title}'
        if names:
            text += '\nAuthors: ' + '; '.join(names)
        if doi:
            text += '\nDOI: ' + doi
        if abstract:
            text += '\nAbstract supplied by library: ' + abstract
        identity = doi or title.lower()
        key = hashlib.sha256(json.dumps([tenant_id, identity]).encode()).hexdigest()
        items[key] = ContextItem(id=key, tenant_id=tenant_id, type=ContextType.NOTE, text=text)
    return list(items.values())
