"""OpenAlex and NIH iCite connectors for citation counts, RCR, and independent-group authorship graphs."""

from __future__ import annotations

from typing import Any

import httpx

from aristotle.connectors.base import (
    ConnectorResult,
    http_get_with_retry,
    make_work_group_id,
    normalize_doi,
)
from aristotle.domain.models import AuthorRef, InstitutionRef, SourceKind, SourceRecord

OPENALEX_BASE = "https://api.openalex.org"
ICITE_BASE = "https://icite.od.nih.gov/api/pubs"


def _reconstruct_openalex_abstract(inverted_index: dict[str, list[int]] | None) -> str:
    if not inverted_index:
        return ""
    pos_map: dict[int, str] = {}
    for word, positions in inverted_index.items():
        for p in positions:
            pos_map[p] = word
    if not pos_map:
        return ""
    return " ".join(pos_map[i] for i in sorted(pos_map))


def parse_openalex_work(work: dict[str, Any]) -> SourceRecord:
    oa_id = str(work.get("id") or "").split("/")[-1]
    ids = work.get("ids") or {}
    pmid_raw = str(ids.get("pmid") or "")
    pmid = pmid_raw.rstrip("/").split("/")[-1] if pmid_raw else None
    doi = normalize_doi(work.get("doi"))
    pmcid_raw = str(ids.get("pmcid") or "")
    pmcid = pmcid_raw.rstrip("/").split("/")[-1] if pmcid_raw else None

    wtype = str(work.get("type") or "").lower()
    is_preprint = wtype == "preprint" or "posted-content" in wtype
    is_review = wtype == "review"
    is_retracted = bool(work.get("is_retracted", False))

    authors: list[AuthorRef] = []
    for auth in work.get("authorships") or []:
        au_obj = auth.get("author") or {}
        disp = str(au_obj.get("display_name") or "").strip()
        if not disp:
            continue
        orcid_raw = str(au_obj.get("orcid") or "")
        orcid = orcid_raw.rstrip("/").split("/")[-1] if orcid_raw else None
        insts = [
            InstitutionRef(
                name=str(inst.get("display_name") or ""),
                ror_id=str(inst.get("ror") or "").rstrip("/").split("/")[-1] or None,
            )
            for inst in (auth.get("institutions") or [])
            if inst.get("display_name")
        ]
        authors.append(AuthorRef(name=disp, orcid=orcid, institutions=insts))

    sid = f"pmid:{pmid}" if pmid else (f"doi:{doi}" if doi else f"openalex:{oa_id}")
    venue = str(((work.get("primary_location") or {}).get("source") or {}).get("display_name") or "")
    pub_year = work.get("publication_year")
    kind = (
        SourceKind.PREPRINT
        if is_preprint
        else (SourceKind.REVIEW if is_review else SourceKind.PRIMARY_PAPER)
    )
    return SourceRecord(
        source_id=sid,
        work_group_id=make_work_group_id(doi=doi, pmid=pmid, fallback_id=oa_id),
        kind=kind,
        pmid=pmid,
        doi=doi,
        pmcid=pmcid,
        openalex_id=oa_id,
        title=str(work.get("title") or "").strip(),
        abstract=_reconstruct_openalex_abstract(work.get("abstract_inverted_index")),
        venue=venue,
        pub_year=int(pub_year) if isinstance(pub_year, int) else None,
        authors=authors,
        is_peer_reviewed=not is_preprint,
        is_retracted=is_retracted,
        url=str(work.get("doi") or work.get("id") or ""),
        raw_metadata={"cited_by_count": int(work.get("cited_by_count") or 0)},
    )


class OpenAlexConnector:
    name = "openalex"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._external_client = client

    async def search(self, query: str, max_results: int = 10) -> ConnectorResult:
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            resp = await http_get_with_retry(
                client,
                f"{OPENALEX_BASE}/works",
                params={"search": query, "per-page": max_results},
            )
            works = resp.json().get("results", [])
            return ConnectorResult(sources=[parse_openalex_work(w) for w in works])
        except Exception as exc:
            return ConnectorResult(error=f"OpenAlex error: {exc}")
        finally:
            if owns_client:
                await client.aclose()

    async def fetch_citing_works(
        self,
        openalex_id_or_doi: str,
        max_citing: int = 20,
    ) -> list[SourceRecord]:
        """Retrieve primary research works citing a target source to inspect independent replication."""
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            work_id = openalex_id_or_doi
            if not work_id.startswith("W"):
                norm = normalize_doi(work_id)
                if not norm:
                    return []
                w_resp = await http_get_with_retry(client, f"{OPENALEX_BASE}/works/https://doi.org/{norm}")
                work_id = str(w_resp.json().get("id") or "").split("/")[-1]
            if not work_id:
                return []
            c_resp = await http_get_with_retry(
                client,
                f"{OPENALEX_BASE}/works",
                params={
                    "filter": f"cites:{work_id},type:article",
                    "per-page": max_citing,
                    "sort": "cited_by_count:desc",
                },
            )
            return [parse_openalex_work(w) for w in c_resp.json().get("results", [])]
        except Exception:
            return []
        finally:
            if owns_client:
                await client.aclose()


class ICiteConnector:
    """Fetches NIH Relative Citation Ratio (RCR) and field-normalized percentiles for PMIDs."""

    name = "icite"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._external_client = client

    async def fetch_metrics(self, pmids: list[str]) -> dict[str, dict[str, Any]]:
        clean = [p.replace("pmid:", "").strip() for p in pmids if p]
        if not clean:
            return {}
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            resp = await http_get_with_retry(
                client,
                ICITE_BASE,
                params={"pmids": ",".join(clean[:100]), "format": "json"},
            )
            data = resp.json().get("data", [])
            out: dict[str, dict[str, Any]] = {}
            for row in data:
                pmid_str = str(row.get("pmid") or "")
                if pmid_str:
                    out[pmid_str] = {
                        "citation_count": int(row.get("citation_count") or 0),
                        "citations_per_year": float(row.get("citations_per_year") or 0.0),
                        "nih_rcr": row.get("relative_citation_ratio"),
                        "nih_percentile": row.get("nih_percentile"),
                        "is_research_article": bool(row.get("is_research_article", True)),
                    }
            return out
        except Exception:
            return {}
        finally:
            if owns_client:
                await client.aclose()
