import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from papers_agent.errors import PaperNotFoundError, PaperSourceError
from papers_agent.types import (
    Doi,
    LocalPath,
    NonEmptyStr,
    Paper,
    PaperSourceName,
    Url,
    UTCDatetime,
)

_EPOCH = datetime.min.replace(tzinfo=UTC)


def _published_sort_key(paper: Paper) -> datetime:
    return paper.published_at or _EPOCH


class PaperSource:
    source: PaperSourceName
    doi_prefix: str | None = None

    def __init__(
        self, source: PaperSourceName, sources: Sequence[PaperSource] = ()
    ) -> None:
        self.source = source
        self._sources: tuple[PaperSource, ...] = tuple(sources)
        self._prepared = False

    def prepare(self) -> None:
        if self._prepared:
            return
        self._prepared = True
        for source in self._sources:
            source.prepare()

    def handles_url(self, url: Url) -> bool:
        if self._sources:
            return any(source.handles_url(url) for source in self._sources)
        try:
            self.doi_for_url(url)
        except PaperNotFoundError:
            return False
        return True

    def handles_doi(self, doi: Doi) -> bool:
        if self._sources:
            return any(source.handles_doi(doi) for source in self._sources)
        return self.doi_prefix is not None and doi.startswith(self.doi_prefix)

    def doi_for_url(self, url: Url) -> Doi:
        for source in self._sources:
            try:
                return source.doi_for_url(url)
            except PaperNotFoundError:
                continue
        raise PaperNotFoundError(f"no paper for url {url}")

    async def search(self, keyword: NonEmptyStr, limit: int) -> list[Paper] | None:
        results, _ = await self._query_all(lambda source: source.search(keyword, limit))
        papers = [paper for batch in results if batch is not None for paper in batch]
        return self._unique_papers(papers, limit)

    async def semantic_search_ids(self, query: NonEmptyStr, limit: int) -> list[str]:
        if not self._sources:
            raise self._unsupported("semantic search")
        results, _ = await self._query_all(
            lambda source: source.semantic_search_ids(query, limit)
        )
        ids = [arxiv_id for batch in results for arxiv_id in batch]
        return list(dict.fromkeys(ids))[:limit]

    async def semantic_search(self, query: NonEmptyStr, limit: int) -> list[Paper]:
        ids = (await self.semantic_search_ids(query, limit))[:limit]
        if not ids:
            return []
        papers = await self.papers_by_ids(ids)
        return [paper for arxiv_id in ids if (paper := papers.get(arxiv_id))]

    async def papers_by_ids(self, arxiv_ids: list[str]) -> dict[str, Paper]:
        if not self._sources:
            raise self._unsupported("batch hydration")
        results, _ = await self._query_all(
            lambda source: source.papers_by_ids(arxiv_ids)
        )
        papers: dict[str, Paper] = {}
        for found in results:
            papers.update(found)
        return papers

    async def get_papers_in_date_range(
        self, start: UTCDatetime, end: UTCDatetime, limit: int
    ) -> list[Paper] | None:
        results, _ = await self._query_all(
            lambda source: source.get_papers_in_date_range(start, end, limit)
        )
        papers = [paper for batch in results if batch is not None for paper in batch]
        return self._unique_papers(papers, limit)

    async def get_paper_by_url(self, url: Url) -> Paper:
        paper = await self._first_paper(lambda source: source.get_paper_by_url(url))
        if paper is None:
            raise PaperNotFoundError(f"no paper for url {url}")
        return paper

    async def get_paper_by_doi(self, doi: Doi) -> Paper:
        paper = await self._first_paper(lambda source: source.get_paper_by_doi(doi))
        if paper is None:
            raise PaperNotFoundError(f"no paper for doi {doi}")
        return paper

    async def _first_paper(
        self, call: Callable[[PaperSource], Awaitable[Paper | None]]
    ) -> Paper | None:
        results, _ = await self._query_all(call)
        return next((paper for paper in results if paper is not None), None)

    async def get_references(self, doi: Doi) -> list[str]:
        return await self._first_supported(
            "reference extraction", lambda source: source.get_references(doi)
        )

    async def get_references_by_url(self, url: Url) -> list[str]:
        return await self.get_references(self.doi_for_url(url))

    async def download_pdf(self, doi: Doi, directory: LocalPath) -> Path:
        return await self._first_supported(
            "pdf download",
            lambda source: source.download_pdf(doi, directory),
        )

    async def get_pdf_text(self, doi: Doi) -> str:
        return await self._first_supported(
            "pdf text extraction", lambda source: source.get_pdf_text(doi)
        )

    async def get_pdf_text_by_url(self, url: Url) -> str:
        return await self.get_pdf_text(self.doi_for_url(url))

    async def get_pdf_images(self, doi: Doi, directory: LocalPath) -> list[Path]:
        return await self._first_supported(
            "pdf image extraction",
            lambda source: source.get_pdf_images(doi, directory),
        )

    async def get_pdf_images_by_url(self, url: Url, directory: LocalPath) -> list[Path]:
        return await self.get_pdf_images(self.doi_for_url(url), directory)

    async def _first_supported[S](
        self,
        capability: str,
        call: Callable[[PaperSource], Awaitable[S]],
    ) -> S:
        values, errors = await self._query_all(call)
        if values:
            return values[0]
        if errors:
            raise errors[-1]
        raise self._unsupported(capability)

    async def _query_all[S](
        self, call: Callable[[PaperSource], Awaitable[S]]
    ) -> tuple[list[S], list[BaseException]]:
        self.prepare()
        outcomes = await asyncio.gather(
            *(call(source) for source in self._sources),
            return_exceptions=True,
        )
        values = [value for value in outcomes if not isinstance(value, BaseException)]
        errors = [value for value in outcomes if isinstance(value, BaseException)]
        return values, errors

    def _unique_papers(self, papers: list[Paper], limit: int) -> list[Paper]:
        unique_by_url: dict[str, Paper] = {}
        for paper in papers:
            unique_by_url.setdefault(paper.url, paper)
        unique = list(unique_by_url.values())
        unique.sort(key=_published_sort_key, reverse=True)
        return unique[:limit]

    def _unsupported(self, capability: str) -> PaperSourceError:
        return PaperSourceError(f"{type(self).__name__} does not support {capability}")
