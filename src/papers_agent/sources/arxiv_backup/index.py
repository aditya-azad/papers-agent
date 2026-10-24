import argparse
import fcntl
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Literal

from papers_agent.config import backup_db
from papers_agent.sources.arxiv_backup.db import configure, connect, read_meta
from papers_agent.sources.arxiv_backup.records import published_date

SCHEMA_VERSION = "4"

_BATCH_ROWS = 10_000
_PROGRESS_EVERY = 200_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS papers (
    id             TEXT PRIMARY KEY,
    submitter      TEXT,
    authors        TEXT,
    title          TEXT,
    comments       TEXT,
    journal_ref    TEXT,
    doi            TEXT,
    report_no      TEXT,
    categories     TEXT,
    license        TEXT,
    abstract       TEXT,
    authors_parsed TEXT,
    versions       TEXT,
    update_date    TEXT
);
CREATE TABLE IF NOT EXISTS paper_date (
    id       TEXT PRIMARY KEY,
    pub_date TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_paper_date ON paper_date(pub_date, id);
CREATE TABLE IF NOT EXISTS paper_doi (
    doi TEXT PRIMARY KEY,
    id  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_paper_doi_id ON paper_doi(id);
CREATE TABLE IF NOT EXISTS papers_dirty (
    id TEXT PRIMARY KEY
);
CREATE VIRTUAL TABLE IF NOT EXISTS paper_fts USING fts5 (
    title,
    abstract,
    content='papers',
    content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS papers_fts_insert AFTER INSERT ON papers BEGIN
    INSERT INTO paper_fts (rowid, title, abstract)
    VALUES (new.rowid, new.title, new.abstract);
END;
CREATE TRIGGER IF NOT EXISTS papers_fts_delete AFTER DELETE ON papers BEGIN
    INSERT INTO paper_fts (paper_fts, rowid, title, abstract)
    VALUES ('delete', old.rowid, old.title, old.abstract);
END;
CREATE TRIGGER IF NOT EXISTS papers_fts_update AFTER UPDATE ON papers BEGIN
    INSERT INTO paper_fts (paper_fts, rowid, title, abstract)
    VALUES ('delete', old.rowid, old.title, old.abstract);
    INSERT INTO paper_fts (rowid, title, abstract)
    VALUES (new.rowid, new.title, new.abstract);
END;
"""

_CLAIM_DIRTY = (
    "DELETE FROM papers_dirty WHERE rowid IN"
    " (SELECT rowid FROM papers_dirty LIMIT ?) RETURNING id"
)

_LOOKUP_COLUMNS = "id, versions, update_date, doi"
_LOOKUP_ROW_QUERY = f"SELECT {_LOOKUP_COLUMNS} FROM papers"

IndexState = Literal["missing", "unindexed", "stale", "ready", "indexing"]


@dataclass(frozen=True)
class IndexInfo:
    papers: int
    dates: int
    dois: int
    fts_tables: int
    pending: int
    meta: dict[str, str]

    @property
    def needs_rebuild(self) -> bool:
        return (
            self.meta.get("schema_version") != SCHEMA_VERSION
            or self.fts_tables != 1
            or self.papers == 0
            or self.dates > self.papers
            or self.dois > self.papers
        )

    @property
    def is_stale(self) -> bool:
        return self.meta.get("papers_count") != str(self.papers) or self.pending > 0


def _lock_unavailable(lock: IO[str]) -> bool:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    return False


def _queue_lookup(
    row: tuple,
    pending_dates: list[tuple[str, str]],
    pending_dois: list[tuple[str, str]],
) -> None:
    arxiv_id, versions_json, update_date, doi = row
    pub_date = published_date(versions_json, update_date)
    if pub_date:
        pending_dates.append((arxiv_id, pub_date))
    if doi:
        pending_dois.append((doi.lower(), arxiv_id))


class Indexer:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._lock_path = db_path.with_name(db_path.name + ".index.lock")
        self._progress_path = db_path.with_name(db_path.name + ".index-progress")

    def state(self) -> IndexState:
        if not self._db_path.exists():
            return "missing"
        if self._lock_is_held():
            return "indexing"
        info = self._inspect()
        if info is None or info.needs_rebuild:
            return "unindexed"
        if info.is_stale:
            return "stale"
        return "ready"

    def status(self) -> dict[str, str]:
        result: dict[str, str] = {"state": self.state()}
        if result["state"] == "missing":
            return result
        with connect(self._db_path) as conn:
            if conn is None:
                return result
            meta = read_meta(conn)
        if meta is None:
            return result
        for key in ("indexed_at", "cutoff"):
            if key in meta:
                result[key] = meta[key]
        try:
            result["progress"] = self._progress_path.read_text()
        except OSError:
            pass
        return result

    def ensure_started(self) -> bool:
        if self.state() in ("ready", "indexing"):
            return False
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "papers_agent.sources.arxiv_backup.index",
                str(self._db_path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True

    def _lock_is_held(self) -> bool:
        try:
            with self._lock_path.open("w") as lock:
                return _lock_unavailable(lock)
        except OSError:
            return True

    def _inspect(self) -> IndexInfo | None:
        with connect(self._db_path) as conn:
            if conn is None:
                return None
            try:
                meta = read_meta(conn)
                if meta is None:
                    return None
                return IndexInfo(
                    papers=conn.execute("SELECT count(*) FROM papers").fetchone()[0],
                    dates=conn.execute(
                        "SELECT count(*) FROM paper_date"
                    ).fetchone()[0],
                    dois=conn.execute("SELECT count(*) FROM paper_doi").fetchone()[0],
                    fts_tables=conn.execute(
                        "SELECT count(*) FROM sqlite_master WHERE name = 'paper_fts'"
                    ).fetchone()[0],
                    pending=conn.execute(
                        "SELECT count(*) FROM papers_dirty"
                    ).fetchone()[0],
                    meta=meta,
                )
            except sqlite3.Error:
                return None

    def run_build(self) -> None:
        try:
            os.nice(10)
        except OSError:
            pass
        with self._lock_path.open("w") as index_lock:
            if _lock_unavailable(index_lock):
                return
            try:
                self._progress_path.unlink(missing_ok=True)
                info = self._inspect()
                if info is None or info.needs_rebuild:
                    self._build()
                elif info.is_stale:
                    self._drain_pending()
            finally:
                self._progress_path.unlink(missing_ok=True)

    def _build(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with connect(self._db_path) as conn:
            if conn is None:
                return
            configure(conn)
            conn.executescript(SCHEMA)
            if not self._rebuild_lookups(conn):
                return
            if not self._rebuild_search_index(conn):
                return
            conn.execute("ANALYZE")
            self._refresh_meta(conn, schema_version=SCHEMA_VERSION)

    def _drain_pending(self) -> None:
        with connect(self._db_path) as conn:
            if conn is None:
                return
            configure(conn)
            conn.executescript(SCHEMA)
            processed = 0
            while True:
                conn.execute("BEGIN")
                claimed = [row[0] for row in conn.execute(_CLAIM_DIRTY, (_BATCH_ROWS,))]
                if not claimed:
                    conn.execute("COMMIT")
                    break
                self._rederive(conn, claimed)
                conn.execute("COMMIT")
                processed += len(claimed)
                self._report_progress(f"{processed} rows indexed")
            self._refresh_meta(conn, schema_version=None)

    def _rebuild_lookups(self, conn: sqlite3.Connection) -> bool:
        try:
            conn.execute("BEGIN")
            self._rederive_rows(conn, conn.execute(_LOOKUP_ROW_QUERY))
            conn.execute("DELETE FROM papers_dirty")
            conn.execute("COMMIT")
            return True
        except sqlite3.Error:
            conn.execute("ROLLBACK")
            return False

    def _rebuild_search_index(self, conn: sqlite3.Connection) -> bool:
        try:
            conn.execute("INSERT INTO paper_fts(paper_fts) VALUES('rebuild')")
        except sqlite3.Error:
            return False
        return True

    def _rederive_rows(self, conn: sqlite3.Connection, rows: Iterator[tuple]) -> None:
        pending_dates: list[tuple[str, str]] = []
        pending_dois: list[tuple[str, str]] = []
        processed = 0
        for processed, row in enumerate(rows, start=1):
            _queue_lookup(row, pending_dates, pending_dois)
            if len(pending_dates) + len(pending_dois) >= 2 * _BATCH_ROWS:
                self._flush_lookups(conn, pending_dates, pending_dois)
                pending_dates, pending_dois = [], []
                if processed % _PROGRESS_EVERY < _BATCH_ROWS:
                    self._report_progress(f"{processed} rows indexed")
        self._flush_lookups(conn, pending_dates, pending_dois)
        if processed % _PROGRESS_EVERY < _BATCH_ROWS:
            self._report_progress(f"{processed} rows indexed")

    def _rederive(self, conn: sqlite3.Connection, ids: list[str]) -> None:
        placeholders = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT {_LOOKUP_COLUMNS} FROM papers WHERE id IN ({placeholders})",
            ids,
        ).fetchall()
        conn.execute(f"DELETE FROM paper_date WHERE id IN ({placeholders})", ids)
        conn.execute(f"DELETE FROM paper_doi WHERE id IN ({placeholders})", ids)
        pending_dates: list[tuple[str, str]] = []
        pending_dois: list[tuple[str, str]] = []
        for row in rows:
            _queue_lookup(row, pending_dates, pending_dois)
        self._flush_lookups(conn, pending_dates, pending_dois)

    def _refresh_meta(
        self, conn: sqlite3.Connection, schema_version: str | None
    ) -> None:
        papers = conn.execute("SELECT count(*) FROM papers").fetchone()[0]
        cutoff = conn.execute("SELECT MAX(pub_date) FROM paper_date").fetchone()
        entries = [
            ("indexed_at", datetime.now(UTC).isoformat()),
            ("cutoff", cutoff[0] if cutoff and cutoff[0] else ""),
            ("papers_count", str(papers)),
        ]
        if schema_version is not None:
            entries.append(("schema_version", schema_version))
        conn.execute("BEGIN")
        conn.executemany(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", entries
        )
        conn.execute("COMMIT")

    def _report_progress(self, text: str) -> None:
        try:
            self._progress_path.write_text(text)
        except OSError:
            pass
        print(text, file=sys.stderr, flush=True)

    def _flush_lookups(
        self,
        conn: sqlite3.Connection,
        dates: list[tuple[str, str]],
        dois: list[tuple[str, str]],
    ) -> None:
        if dates:
            conn.executemany(
                "INSERT OR REPLACE INTO paper_date (id, pub_date) VALUES (?, ?)",
                dates,
            )
        if dois:
            conn.executemany(
                "INSERT OR REPLACE INTO paper_doi (doi, id) VALUES (?, ?)",
                dois,
            )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Index pending papers in the arXiv backup database;"
            " run manually when the server is not running"
        )
    )
    parser.add_argument(
        "db",
        nargs="?",
        type=Path,
        default=None,
        help="path to the backup database (default: the configured backup_db)",
    )
    args = parser.parse_args()
    db_path = args.db if args.db is not None else backup_db()
    indexer = Indexer(db_path)
    indexer.run_build()
    for key, value in indexer.status().items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()
