import asyncio
import hashlib
import json
import os
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from pydantic import ValidationError

from papers_agent.types import Paper

_DEFAULT_DB_PATH = Path.home() / ".papers-agent-cache" / "cache.sqlite3"

_CACHE_TTL = timedelta(days=3)

_SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    source TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    doi TEXT NOT NULL,
    data TEXT NOT NULL,
    cached_at TEXT NOT NULL,
    PRIMARY KEY (source, cache_key)
);
CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers (source, doi);
CREATE TABLE IF NOT EXISTS query_results (
    cache_key TEXT PRIMARY KEY,
    paper_urls TEXT NOT NULL,
    cached_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS text_results (
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    doi TEXT NOT NULL,
    content TEXT NOT NULL,
    cached_at TEXT NOT NULL,
    PRIMARY KEY (source, kind, doi)
);
CREATE TABLE IF NOT EXISTS pdf_results (
    source TEXT NOT NULL,
    doi TEXT NOT NULL,
    content BLOB NOT NULL,
    cached_at TEXT NOT NULL,
    PRIMARY KEY (source, doi)
);
"""

T = TypeVar("T")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _no_extra(value: object) -> tuple:
    return ()


def _paper_from_json(value: object) -> Paper | None:
    try:
        return Paper.model_validate_json(value)
    except ValidationError:
        return None


def _decode_paper(row: object) -> Paper | None:
    return _paper_from_json(row[0])


def _decode_paper_data_column(row: object) -> Paper | None:
    return _paper_from_json(row[1])


def _encode_urls(urls: list[str]) -> str:
    return json.dumps(urls)


def _decode_urls(row: object) -> list[str] | None:
    try:
        urls = json.loads(row[0])
    except ValueError:
        return None
    return urls if isinstance(urls, list) else None


def _identity(value: Any) -> Any:
    return value


def _first_column(row: tuple) -> Any:
    return row[0]


@dataclass(frozen=True)
class _Table:
    name: str
    keys: tuple[str, ...]
    content: str
    encode: Callable[[Any], Any]
    decode: Callable[[Any], Any | None]
    extra: tuple[str, ...] = ()
    extra_of: Callable[[Any], tuple] = _no_extra


_PAPERS = _Table(
    "papers",
    ("source", "cache_key"),
    "data",
    lambda paper: paper.model_dump_json(),
    _decode_paper,
    extra=("doi",),
    extra_of=lambda paper: (paper.doi,),
)
_QUERY_RESULTS = _Table(
    "query_results",
    ("cache_key",),
    "paper_urls",
    _encode_urls,
    _decode_urls,
)
_TEXT_RESULTS = _Table(
    "text_results",
    ("source", "kind", "doi"),
    "content",
    _identity,
    _first_column,
)
_PDF_RESULTS = _Table(
    "pdf_results",
    ("source", "doi"),
    "content",
    _identity,
    _first_column,
)


class SourceCache:
    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            env_path = os.environ.get("PAPERS_AGENT_CACHE_DB")
            path = Path(env_path) if env_path else _DEFAULT_DB_PATH
        self._path = path
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None

    @staticmethod
    def query_key(source: str, scope: str, params: dict[str, str]) -> str:
        canonical = json.dumps(
            [source, scope, sorted(params.items())], separators=(",", ":")
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    def _open(self) -> sqlite3.Connection | None:
        if self._connection is not None:
            return self._connection
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self._path, check_same_thread=False)
            connection.execute("PRAGMA journal_mode=WAL")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version != _SCHEMA_VERSION:
                connection.executescript(
                    "DROP TABLE IF EXISTS papers;"
                    " DROP TABLE IF EXISTS query_results;"
                    " DROP TABLE IF EXISTS text_results;"
                    " DROP TABLE IF EXISTS pdf_results;"
                )
                connection.executescript(_SCHEMA)
                connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            else:
                connection.executescript(_SCHEMA)
            connection.commit()
        except (OSError, sqlite3.Error):
            return None
        self._connection = connection
        return connection

    async def _run(self, operation: Callable[[sqlite3.Connection], T]) -> T | None:
        def task() -> T | None:
            connection = self._open()
            if connection is None:
                return None
            try:
                with self._lock:
                    return operation(connection)
            except sqlite3.Error:
                return None

        return await asyncio.to_thread(task)

    @staticmethod
    def _insert_sql(spec: _Table) -> str:
        columns = (*spec.keys, *spec.extra, spec.content, "cached_at")
        placeholders = ", ".join("?" for _ in columns)
        return (
            f"INSERT OR REPLACE INTO {spec.name} ({', '.join(columns)})"
            f" VALUES ({placeholders})"
        )

    @staticmethod
    def _where(spec: _Table) -> str:
        return " AND ".join(f"{column} = ?" for column in spec.keys)

    @staticmethod
    def _touch(
        connection: sqlite3.Connection,
        table: str,
        where: str,
        params: tuple,
    ) -> None:
        connection.execute(
            f"UPDATE {table} SET cached_at = ? WHERE {where}", (_now(), *params)
        )

    async def _get_with_touch(
        self,
        spec: _Table,
        select_sql: str,
        select_params: tuple,
        touch_values: Callable[[tuple], tuple],
        decode: Callable[[Any], Any | None],
    ) -> Any | None:
        where = self._where(spec)

        def operation(connection: sqlite3.Connection) -> Any | None:
            row = connection.execute(select_sql, select_params).fetchone()
            if row is None:
                return None
            self._touch(connection, spec.name, where, touch_values(row))
            connection.commit()
            return decode(row)

        return await self._run(operation)

    async def _get(self, spec: _Table, key_values: tuple) -> T | None:
        return await self._get_with_touch(
            spec,
            f"SELECT {spec.content} FROM {spec.name} WHERE {self._where(spec)}",
            key_values,
            lambda row: key_values,
            spec.decode,
        )

    async def _put(self, spec: _Table, key_values: tuple, value: Any) -> None:
        insert_sql = self._insert_sql(spec)

        def operation(connection: sqlite3.Connection) -> None:
            connection.execute(
                insert_sql,
                (*key_values, *spec.extra_of(value), spec.encode(value), _now()),
            )
            connection.commit()

        await self._run(operation)

    async def evict_stale(self) -> None:
        def operation(connection: sqlite3.Connection) -> None:
            cutoff = (datetime.now(UTC) - _CACHE_TTL).isoformat()
            for spec in (_PAPERS, _QUERY_RESULTS, _TEXT_RESULTS, _PDF_RESULTS):
                connection.execute(
                    f"DELETE FROM {spec.name} WHERE cached_at < ?", (cutoff,)
                )
            connection.commit()

        await self._run(operation)

    async def get_paper_by_url(self, source: str, url: str) -> Paper | None:
        return await self._get(_PAPERS, (source, url))

    async def get_paper_by_doi(self, source: str, doi: str) -> Paper | None:
        return await self._get_with_touch(
            _PAPERS,
            "SELECT cache_key, data FROM papers WHERE source = ? AND doi = ?"
            " ORDER BY cached_at DESC LIMIT 1",
            (source, doi),
            lambda row: (source, row[0]),
            _decode_paper_data_column,
        )

    async def put_paper(self, source: str, paper: Paper) -> None:
        await self.put_papers(source, [paper])

    async def put_papers(self, source: str, papers: list[Paper]) -> None:
        if not papers:
            return
        insert_sql = self._insert_sql(_PAPERS)

        def operation(connection: sqlite3.Connection) -> None:
            cached_at = _now()
            connection.executemany(
                insert_sql,
                [
                    (source, paper.url, paper.doi, paper.model_dump_json(), cached_at)
                    for paper in papers
                ],
            )
            connection.commit()

        await self._run(operation)

    async def get_papers_by_urls(
        self, source: str, urls: list[str]
    ) -> dict[str, Paper]:
        if not urls:
            return {}
        where = self._where(_PAPERS)
        placeholders = ", ".join("?" * len(urls))
        select = (
            f"SELECT cache_key, {_PAPERS.content} FROM {_PAPERS.name}"
            f" WHERE source = ? AND cache_key IN ({placeholders})"
        )

        def operation(connection: sqlite3.Connection) -> dict[str, Paper]:
            papers: dict[str, Paper] = {}
            for cache_key, data in connection.execute(select, (source, *urls)):
                paper = _paper_from_json(data)
                if paper is not None:
                    self._touch(connection, _PAPERS.name, where, (source, cache_key))
                    papers[cache_key] = paper
            if papers:
                connection.commit()
            return papers

        return await self._run(operation) or {}

    async def get_query_result(self, cache_key: str) -> list[str] | None:
        return await self._get(_QUERY_RESULTS, (cache_key,))

    async def put_query_result(self, cache_key: str, paper_urls: list[str]) -> None:
        await self._put(_QUERY_RESULTS, (cache_key,), paper_urls)

    async def get_text(self, source: str, kind: str, doi: str) -> str | None:
        return await self._get(_TEXT_RESULTS, (source, kind, doi))

    async def put_text(self, source: str, kind: str, doi: str, content: str) -> None:
        await self._put(_TEXT_RESULTS, (source, kind, doi), content)

    async def get_pdf(self, source: str, doi: str) -> bytes | None:
        return await self._get(_PDF_RESULTS, (source, doi))

    async def put_pdf(self, source: str, doi: str, content: bytes) -> None:
        await self._put(_PDF_RESULTS, (source, doi), content)
