"""Base connector protocol, identifier helpers, and rate-limited HTTP client."""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Iterable
from typing import Any, Protocol

import httpx

from aristotle.domain.models import SequenceRecord, SourceKind, SourceRecord, StructureRecord

OPENALEX_MAILTO_WARNING = (
    "OPENALEX_MAILTO is not set; OpenAlex may return HTTP 429 and miss preprints/ML venues. "
    "Export OPENALEX_MAILTO=<your-email> to use the OpenAlex polite pool. "
    "Biomedical PMIDs will still use NIH iCite, PubMed efetch/elink, and Europe PMC for citing works."
)

_NON_PRIMARY_PUBTYPE_EXACT = {
    "review",
    "review-article",
    "systematic review",
    "scoping review",
    "narrative review",
    "mini-review",
    "minireview",
    "meta-analysis",
    "editorial",
    "comment",
    "commentary",
    "perspective",
    "letter",
    "news",
    "news & views",
    "opinion",
    "viewpoint",
    "erratum",
    "corrigendum",
    "published erratum",
    "book review",
    "paratext",
    "introductory journal article",
    "lecture",
    "interview",
    "biography",
    "autobiography",
    "congress",
    "practice guideline",
    "guideline",
    "consensus development conference",
}

_NON_PRIMARY_PUBTYPE_SUBSTRINGS = (
    "systematic review",
    "scoping review",
    "narrative review",
    "mini-review",
    "minireview",
    "review-article",
    "meta-analysis",
    "editorial",
    "commentary",
    "perspective",
    "book review",
    "erratum",
    "corrigendum",
    "news & views",
    "practice guideline",
)


def is_openalex_mailto_configured() -> bool:
    """Return True if a non-empty OPENALEX_MAILTO (or OPENALEX_API_KEY) is present in the environment."""
    return bool(os.environ.get("OPENALEX_MAILTO", "").strip() or os.environ.get("OPENALEX_API_KEY", "").strip())


def is_non_primary_publication_type(pub_types: Iterable[str | None]) -> bool:
    """Return True if any publication type marks the work as a review, editorial, comment, or perspective."""
    for raw in pub_types:
        if not raw:
            continue
        cleaned = re.sub(r"\s+", " ", str(raw).strip().lower())
        if not cleaned or cleaned == "peer-reviewed":
            continue
        if cleaned in _NON_PRIMARY_PUBTYPE_EXACT:
            return True
        if any(sub in cleaned for sub in _NON_PRIMARY_PUBTYPE_SUBSTRINGS):
            return True
    return False


def deduplicate_citing_works(works: list[SourceRecord]) -> list[SourceRecord]:
    """Deduplicate citing works across OpenAlex, PubMed, and Europe PMC by PMID, DOI, and work_group_id."""
    merged: list[SourceRecord] = []
    key_to_idx: dict[str, int] = {}

    for cw in works:
        keys: list[str] = []
        if cw.pmid:
            keys.append(f"pmid:{cw.pmid.strip()}")
        norm_doi = normalize_doi(cw.doi)
        if norm_doi:
            keys.append(f"doi:{norm_doi}")
        if cw.work_group_id:
            keys.append(cw.work_group_id.lower())
        if cw.source_id:
            keys.append(f"sid:{cw.source_id.lower()}")

        existing_idx: int | None = None
        for k in keys:
            if k in key_to_idx:
                existing_idx = key_to_idx[k]
                break

        if existing_idx is None:
            idx = len(merged)
            merged.append(cw)
            for k in keys:
                key_to_idx[k] = idx
        else:
            prev = merged[existing_idx]
            # Merge richer metadata: prefer richer author list (with institutions/ORCIDs),
            # preserve REVIEW/PREPRINT/retracted flags conservatively, and combine identifiers.
            prev_author_score = sum(
                1 + (2 if a.orcid else 0) + (2 if a.institutions else 0) for a in prev.authors
            )
            cw_author_score = sum(
                1 + (2 if a.orcid else 0) + (2 if a.institutions else 0) for a in cw.authors
            )
            chosen_authors = cw.authors if cw_author_score > prev_author_score else prev.authors

            # Conservative kind resolution: if any source marks it REVIEW or PREPRINT, preserve that
            chosen_kind = prev.kind
            if SourceKind.REVIEW in (prev.kind, cw.kind):
                chosen_kind = SourceKind.REVIEW
            elif SourceKind.PREPRINT in (prev.kind, cw.kind) and prev.kind != SourceKind.PRIMARY_PAPER:
                chosen_kind = SourceKind.PREPRINT

            prev_pub_types = list(prev.raw_metadata.get("publication_types") or [])
            cw_pub_types = list(cw.raw_metadata.get("publication_types") or [])
            merged_pub_types = list(dict.fromkeys([*prev_pub_types, *cw_pub_types]))
            if is_non_primary_publication_type(merged_pub_types):
                chosen_kind = SourceKind.REVIEW

            merged_meta = {**prev.raw_metadata, **cw.raw_metadata}
            if merged_pub_types:
                merged_meta["publication_types"] = merged_pub_types

            updated = prev.model_copy(
                update={
                    "pmid": prev.pmid or cw.pmid,
                    "doi": prev.doi or norm_doi,
                    "pmcid": prev.pmcid or cw.pmcid,
                    "openalex_id": prev.openalex_id or cw.openalex_id,
                    "title": prev.title or cw.title,
                    "abstract": prev.abstract if len(prev.abstract) >= len(cw.abstract) else cw.abstract,
                    "venue": prev.venue or cw.venue,
                    "pub_year": prev.pub_year or cw.pub_year,
                    "authors": chosen_authors,
                    "kind": chosen_kind,
                    "is_retracted": prev.is_retracted or cw.is_retracted,
                    "raw_metadata": merged_meta,
                }
            )
            merged[existing_idx] = updated
            for k in keys:
                key_to_idx[k] = existing_idx

    return merged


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
