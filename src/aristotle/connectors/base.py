"""Base connector protocol, identifier helpers, and rate-limited HTTP client."""

from __future__ import annotations

import asyncio
import os
import re
from typing import Any, Protocol

import httpx

from aristotle.domain.models import SequenceRecord, SourceRecord, StructureRecord


def normalize_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    cleaned = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi.strip(), flags=re.IGNORECASE)
    return cleaned.lower() or None


def make_work_group_id(
    doi: str | None = None,
    pmid: str | None = None,
    linked_journal_doi: str | None = None,
    fallback_id: str = "",
) -> str:
    """Group a preprint and its published journal article under one canonical `work_group_id`."""
    canonical_doi = normalize_doi(linked_journal_doi) or normalize_doi(doi)
    if canonical_doi:
        return f"work:doi:{canonical_doi}"
    if pmid:
        return f"work:pmid:{pmid}"
    return f"work:{fallback_id}"


class ConnectorResult:
    def __init__(
        self,
        sources: list[SourceRecord] | None = None,
        sequences: list[SequenceRecord] | None = None,
        structures: list[StructureRecord] | None = None,
        error: str | None = None,
    ) -> None:
        self.sources = sources or []
        self.sequences = sequences or []
        self.structures = structures or []
        self.error = error


class SourceConnector(Protocol):
    name: str

    async def search(self, query: str, max_results: int = 10) -> ConnectorResult: ...


async def http_get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    retries: int = 2,
) -> httpx.Response:
    mailto = os.environ.get("OPENALEX_MAILTO", "aristotle-agent@example.org")
    merged_headers = {"User-Agent": f"AristotleAgent/0.1 (mailto:{mailto})"}
    if headers:
        merged_headers.update(headers)

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = await client.get(url, params=params, headers=merged_headers, timeout=25.0)
            if resp.status_code in (429, 502, 503, 504) and attempt < retries:
                await asyncio.sleep(1.0 * (2**attempt))
                continue
            resp.raise_for_status()
            return resp
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(0.75 * (2**attempt))
    assert last_exc is not None
    raise last_exc
