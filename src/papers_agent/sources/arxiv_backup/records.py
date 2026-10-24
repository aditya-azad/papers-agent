import json
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from papers_agent.errors import PaperSourceError
from papers_agent.sources.arxiv.paper import paper_from_arxiv_fields
from papers_agent.types import Paper


def published_at(versions_json: str | None, update_date: str | None) -> datetime | None:
    try:
        versions = json.loads(versions_json) if versions_json else []
    except json.JSONDecodeError:
        versions = []
    created = (
        versions[0].get("created")
        if versions and isinstance(versions[0], dict)
        else None
    )
    if isinstance(created, str) and created:
        try:
            return parsedate_to_datetime(created).astimezone(UTC)
        except (TypeError, ValueError):
            pass
    if update_date:
        try:
            return datetime.fromisoformat(update_date).replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def published_date(versions_json: str | None, update_date: str | None) -> str | None:
    published = published_at(versions_json, update_date)
    return published.date().isoformat() if published else None


def authors_from_json(value: str | None) -> list[str]:
    try:
        parsed = json.loads(value) if value else []
    except json.JSONDecodeError:
        return []
    authors: list[str] = []
    for entry in parsed:
        if not isinstance(entry, (list, tuple)):
            continue
        parts = [str(part).strip() for part in entry if str(part or "").strip()]
        if len(parts) >= 2:
            last, forenames, *suffix = parts
            parts = [forenames, last, *suffix]
        name = " ".join(parts)
        if name:
            authors.append(name)
    return authors


def paper_from_row(row: tuple) -> Paper | None:
    arxiv_id, title, authors_parsed, versions_json, update_date, doi, abstract = row
    try:
        return paper_from_arxiv_fields(
            base_id=arxiv_id.lower(),
            name=title,
            doi=doi or None,
            authors=authors_from_json(authors_parsed),
            abstract=abstract or "",
            published_at=published_at(versions_json, update_date),
        )
    except PaperSourceError:
        return None
