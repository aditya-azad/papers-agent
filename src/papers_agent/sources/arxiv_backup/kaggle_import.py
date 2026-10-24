import argparse
import json
import sqlite3
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from papers_agent.config import backup_db
from papers_agent.sources.arxiv_backup.db import configure
from papers_agent.sources.arxiv_backup.index import SCHEMA, Indexer

_BATCH_SIZE = 50_000
_PROGRESS_EVERY = 200_000

_COLUMNS = (
    "id",
    "submitter",
    "authors",
    "title",
    "comments",
    "journal_ref",
    "doi",
    "report_no",
    "categories",
    "license",
    "abstract",
    "authors_parsed",
    "versions",
    "update_date",
)

_ASSIGNMENTS = ", ".join(
    f"{column} = excluded.{column}" for column in _COLUMNS if column != "id"
)
_DIFFERS = " OR ".join(
    f"p.{column} IS NOT s.{column}" for column in _COLUMNS if column != "id"
)
_CHANGED = " OR ".join(
    f"papers.{column} IS NOT excluded.{column}" for column in _COLUMNS if column != "id"
)

_STAGE_SCHEMA = (
    f"CREATE TEMP TABLE _staged (id TEXT PRIMARY KEY, {', '.join(_COLUMNS[1:])})"
)
_STAGE_INSERT = (
    f"INSERT OR REPLACE INTO _staged ({', '.join(_COLUMNS)})"
    f" VALUES ({', '.join('?' * len(_COLUMNS))})"
)
_MARK_DIRTY = (
    "INSERT OR IGNORE INTO papers_dirty (id)"
    " SELECT s.id FROM _staged s LEFT JOIN papers p ON p.id = s.id"
    f" WHERE p.id IS NULL OR {_DIFFERS}"
)
_UPSERT = (
    f"INSERT INTO papers ({', '.join(_COLUMNS)})"
    f" SELECT {', '.join(_COLUMNS)} FROM _staged WHERE true"
    f" ON CONFLICT(id) DO UPDATE SET {_ASSIGNMENTS}"
    f" WHERE {_CHANGED}"
)


def _text(record: dict, key: str) -> str | None:
    value = record.get(key)
    return value if isinstance(value, str) and value else None


def _json_text(value: object) -> str | None:
    return json.dumps(value) if value else None


def _row(record: dict) -> tuple:
    return (
        _text(record, "id"),
        _text(record, "submitter"),
        _text(record, "authors"),
        _text(record, "title"),
        _text(record, "comments"),
        _text(record, "journal-ref"),
        _text(record, "doi"),
        _text(record, "report-no"),
        _text(record, "categories"),
        _text(record, "license"),
        _text(record, "abstract"),
        _json_text(record.get("authors_parsed")),
        _json_text(record.get("versions")),
        _text(record, "update_date"),
    )


def _open_jsonl(path: Path) -> IO[bytes]:
    if path.suffix == ".zip":
        archive = zipfile.ZipFile(path)
        member = next(name for name in archive.namelist() if name.endswith(".json"))
        return archive.open(member)
    return path.open("rb")


def _iter_jsonl(path: Path) -> Iterator[dict]:
    with _open_jsonl(path) as raw:
        for line in raw:
            line = line.strip()
            if line:
                yield json.loads(line)


def _write_batch(conn: sqlite3.Connection, batch: list[tuple]) -> int:
    conn.execute("DELETE FROM _staged")
    conn.executemany(_STAGE_INSERT, batch)
    existing = conn.execute(
        "SELECT count(*) FROM _staged s JOIN papers p ON p.id = s.id"
    ).fetchone()[0]
    conn.execute(_MARK_DIRTY)
    conn.execute(_UPSERT)
    return existing


@dataclass
class _ImportCounts:
    total: int = 0
    new: int = 0
    updated: int = 0

    def add(self, batch: list[tuple], existing: int) -> None:
        self.total += len(batch)
        self.new += len(batch) - existing
        self.updated += existing


def _convert_records(conn: sqlite3.Connection, input_path: Path) -> tuple[int, int, int]:
    counts = _ImportCounts()
    batch: list[tuple] = []
    for record in _iter_jsonl(input_path):
        batch.append(_row(record))
        if len(batch) < _BATCH_SIZE:
            continue
        counts.add(batch, _write_batch(conn, batch))
        batch = []
        if counts.total % _PROGRESS_EVERY < _BATCH_SIZE:
            print(f"{counts.total} records imported", flush=True)
    if batch:
        counts.add(batch, _write_batch(conn, batch))
    return counts.total, counts.new, counts.updated


def convert(input_path: Path, output_path: Path) -> tuple[int, int, int]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(output_path)
    try:
        conn.executescript(SCHEMA)
        conn.execute(_STAGE_SCHEMA)
        configure(conn)
        counts = _convert_records(conn, input_path)
        conn.commit()
    finally:
        conn.close()
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Import the Kaggle arXiv metadata snapshot"
            " (arxiv-metadata-oai-snapshot.json) into the papers-agent"
            " search database"
        )
    )
    parser.add_argument(
        "input",
        type=Path,
        help="path to the Kaggle archive.zip or the extracted .json file",
    )
    args = parser.parse_args()
    if not args.input.is_file():
        raise SystemExit(f"input file not found: {args.input}")
    output_path = backup_db()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    total, new, updated = convert(args.input, output_path)
    print(
        f"done: {total:,} records written to {output_path}"
        f" ({new:,} new, {updated:,} updated)"
    )
    if Indexer(output_path).ensure_started():
        print("index refresh started in the background", flush=True)


if __name__ == "__main__":
    main()
