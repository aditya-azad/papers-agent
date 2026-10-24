import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

from papers_agent.config import backup_db
from papers_agent.sources.arxiv.paper import (
    ARXIV_DOI_PREFIX,
    arxiv_id_from_doi,
    arxiv_id_from_url,
    doi_for_arxiv_url,
)
from papers_agent.sources.arxiv_backup.db import connect
from papers_agent.sources.arxiv_backup.index import Indexer
from papers_agent.sources.arxiv_backup.records import paper_from_row
from papers_agent.sources.base import PaperSource
from papers_agent.types import (
    Doi,
    NonEmptyStr,
    Paper,
    Url,
    UTCDatetime,
)

_CHUNK = 100

_PAPER_ROW_COLUMNS = (
    "id",
    "title",
    "authors_parsed",
    "versions",
    "update_date",
    "doi",
    "abstract",
)
_PREFIXED_COLUMNS = ", ".join(f"p.{column}" for column in _PAPER_ROW_COLUMNS)
_PAPER_ROW_QUERY = f"SELECT {', '.join(_PAPER_ROW_COLUMNS)} FROM papers WHERE id = ?"
_CUTOFF_QUERY = "SELECT value FROM meta WHERE key = 'cutoff'"
_FTS_SEARCH_QUERY = (
    f"SELECT {_PREFIXED_COLUMNS}"
    " FROM (SELECT rowid AS f_rowid FROM paper_fts"
    " WHERE paper_fts MATCH ? ORDER BY rank LIMIT ?) m"
    " JOIN papers p ON p.rowid = m.f_rowid"
)
_DATE_RANGE_QUERY = (
    f"SELECT {_PREFIXED_COLUMNS}"
    " FROM paper_date d JOIN papers p ON p.id = d.id"
    " WHERE d.pub_date >= ? AND d.pub_date <= ?"
    " ORDER BY d.pub_date DESC, d.id DESC LIMIT ?"
)


def _fts_match_query(keyword: str) -> str:
    tokens = keyword.split()
    return " ".join(f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens)


class ArxivBackupSource(PaperSource):
    doi_prefix = ARXIV_DOI_PREFIX

    def __init__(self, db_path: Path | None = None) -> None:
        super().__init__("arxiv")
        self._db_path = db_path if db_path is not None else backup_db()
        self._indexer = Indexer(self._db_path)

    @property
    def indexer(self) -> Indexer:
        return self._indexer

    def prepare(self) -> None:
        self._indexer.ensure_started()

    def doi_for_url(self, url: Url) -> Doi:
        return doi_for_arxiv_url(url)

    async def search(self, keyword: NonEmptyStr, limit: int) -> list[Paper] | None:
        return await asyncio.to_thread(self._search_sync, keyword, limit)

    async def papers_by_ids(self, arxiv_ids: list[str]) -> dict[str, Paper]:
        return await asyncio.to_thread(self._papers_by_ids_sync, arxiv_ids)

    async def get_papers_in_date_range(
        self, start: UTCDatetime, end: UTCDatetime, limit: int
    ) -> list[Paper] | None:
        return await asyncio.to_thread(self._date_range_sync, start, end, limit)

    async def get_paper_by_url(self, url: Url) -> Paper | None:
        arxiv_id = arxiv_id_from_url(url)
        if arxiv_id is None:
            return None
        return await asyncio.to_thread(self._paper_by_id_sync, arxiv_id)

    async def get_paper_by_doi(self, doi: Doi) -> Paper | None:
        arxiv_id = arxiv_id_from_doi(doi)
        if arxiv_id is None:
            return None
        return await asyncio.to_thread(self._paper_by_id_sync, arxiv_id)

    def _select_rows(self, query: str, params: tuple) -> list[tuple] | None:
        with connect(self._db_path) as conn:
            if conn is None:
                return None
            try:
                return conn.execute(query, params).fetchall()
            except sqlite3.Error:
                return None

    def _paper_by_id_sync(self, arxiv_id: str) -> Paper | None:
        rows = self._select_rows(_PAPER_ROW_QUERY, (arxiv_id,))
        return paper_from_row(rows[0]) if rows else None

    def _papers_by_ids_sync(self, arxiv_ids: list[str]) -> dict[str, Paper]:
        papers: dict[str, Paper] = {}
        for start in range(0, len(arxiv_ids), _CHUNK):
            chunk = arxiv_ids[start : start + _CHUNK]
            placeholders = ",".join("?" * len(chunk))
            rows = self._select_rows(
                f"SELECT {', '.join(_PAPER_ROW_COLUMNS)}"
                f" FROM papers WHERE id IN ({placeholders})",
                chunk,
            )
            if rows is None:
                return papers
            for row in rows:
                paper = paper_from_row(row)
                if paper is not None:
                    papers[row[0]] = paper
        return papers

    def _search_sync(self, keyword: str, limit: int) -> list[Paper] | None:
        rows = self._select_rows(_FTS_SEARCH_QUERY, (_fts_match_query(keyword), limit))
        if rows is None:
            return None
        return [paper for row in rows if (paper := paper_from_row(row))]

    def _date_range_sync(
        self, start: datetime, end: datetime, limit: int
    ) -> list[Paper] | None:
        cutoff = self._select_rows(_CUTOFF_QUERY, ())
        if not cutoff or end.date().isoformat() > cutoff[0][0]:
            return None
        rows = self._select_rows(
            _DATE_RANGE_QUERY,
            (start.date().isoformat(), end.date().isoformat(), limit),
        )
        if rows is None:
            return None
        return [paper for row in rows if (paper := paper_from_row(row))]
