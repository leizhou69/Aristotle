"""OpenAlex, NIH iCite, and multi-source citing-works aggregation for independent-group replication scoring."""

from __future__ import annotations

import os
from typing import Any

import httpx

from aristotle.connectors.base import (
    ConnectorResult,
    deduplicate_citing_works,
    http_get_with_retry,
    is_non_primary_publication_type,
    make_work_group_id,
    normalize_doi,
)
from aristotle.domain.models import AuthorRef, InstitutionRef, SourceKind, SourceRecord

OPENALEX_BASE = "https://api.openalex.org"
ICITE_BASE = "https://icite.od.nih.gov/api/pubs"


def _openalex_auth_params() -> dict[str, str]:
    params: dict[str, str] = {}
    mailto = os.environ.get("OPENALEX_MAILTO", "").strip()
    if mailto:
        params["mailto"] = mailto
    api_key = os.environ.get("OPENALEX_API_KEY", "").strip()
    if api_key:
        params["api_key"] = api_key
    return params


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

    wtype = str(work.get("type") or "").strip().lower()
    wtype_crossref = str(work.get("type_crossref") or "").strip().lower()
    pub_types = [t for t in dict.fromkeys([wtype, wtype_crossref]) if t]
    is_preprint = wtype == "preprint" or "posted-content" in wtype or "posted-content" in wtype_crossref
    is_review = is_non_primary_publication_type(pub_types)
    is_retracted = bool(work.get("is_retracted", False))

    authors: list[AuthorRef] = []
    for auth in work.get("authorships") or []:
        au_obj = auth.get("author") or {}
        disp = str(au_obj.get("display_name") or "").strip()
        if not disp:
            continue
        orcid_raw = str(au_obj.get("orcid") or "")
        orcid = orcid_raw.rstrip("/").split("/")[-1] if orcid_raw else None
        insts = []
        for inst in auth.get("institutions") or []:
            disp_name = str(inst.get("display_name") or "").strip()
            if not disp_name:
                continue
            cc = str(inst.get("country_code") or "").strip().upper()
            full_inst = f"{disp_name} ({cc})" if (cc and f"({cc})" not in disp_name) else disp_name
            insts.append(
                InstitutionRef(
                    name=full_inst,
                    ror_id=str(inst.get("ror") or "").rstrip("/").split("/")[-1] or None,
                )
            )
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
        raw_metadata={
            "cited_by_count": int(work.get("cited_by_count") or 0),
            "openalex_type": wtype,
            "publication_types": pub_types,
        },
    )


class OpenAlexConnector:
    name = "openalex"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._external_client = client

    async def search(self, query: str, max_results: int = 10) -> ConnectorResult:
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            params: dict[str, Any] = {"search": query, "per-page": max_results, **_openalex_auth_params()}
            resp = await http_get_with_retry(
                client,
                f"{OPENALEX_BASE}/works",
                params=params,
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
            auth_params = _openalex_auth_params()
            work_id = openalex_id_or_doi.strip()
            if work_id.startswith("pmid:"):
                pmid_num = work_id.replace("pmid:", "").strip()
                w_resp = await http_get_with_retry(
                    client,
                    f"{OPENALEX_BASE}/works/https://pubmed.ncbi.nlm.nih.gov/{pmid_num}",
                    params=auth_params or None,
                )
                work_id = str(w_resp.json().get("id") or "").split("/")[-1]
            elif not work_id.startswith("W"):
                norm = normalize_doi(work_id)
                if not norm:
                    return []
                w_resp = await http_get_with_retry(
                    client,
                    f"{OPENALEX_BASE}/works/https://doi.org/{norm}",
                    params=auth_params or None,
                )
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
                    **auth_params,
                },
            )
            return [parse_openalex_work(w) for w in c_resp.json().get("results", [])]
        except Exception:
            return []
        finally:
            if owns_client:
                await client.aclose()


class ICiteConnector:
    """Fetches NIH Relative Citation Ratio (RCR), field-normalized percentiles, and `cited_by` PMIDs."""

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
            out: dict[str, dict[str, Any]] = {}
            for start in range(0, len(clean), 100):
                batch = clean[start : start + 100]
                resp = await http_get_with_retry(
                    client,
                    ICITE_BASE,
                    params={"pmids": ",".join(batch), "format": "json"},
                )
                data = resp.json().get("data", [])
                for row in data:
                    pmid_str = str(row.get("pmid") or "").strip()
                    if pmid_str:
                        cited_by_raw = row.get("cited_by") or []
                        cited_by = [str(p).strip() for p in cited_by_raw if str(p).strip()]
                        out[pmid_str] = {
                            "citation_count": int(row.get("citation_count") or 0),
                            "citations_per_year": float(row.get("citations_per_year") or 0.0),
                            "nih_rcr": row.get("relative_citation_ratio"),
                            "nih_percentile": row.get("nih_percentile"),
                            "is_research_article": bool(row.get("is_research_article", True)),
                            "cited_by": cited_by,
                        }
            return out
        except Exception:
            return {}
        finally:
            if owns_client:
                await client.aclose()


async def fetch_citing_works_multi_source(
    source: SourceRecord,
    *,
    openalex: OpenAlexConnector | None = None,
    pubmed: Any | None = None,
    europepmc: Any | None = None,
    icite_row: dict[str, Any] | None = None,
    max_citing: int = 20,
) -> list[SourceRecord]:
    """Aggregate and deduplicate citing works from OpenAlex, NIH iCite + PubMed (efetch/elink), and Europe PMC.

    An OpenAlex HTTP 429 or error never zeroes out citing works for PMID-bearing or Europe PMC-indexed sources.
    """
    gathered: list[SourceRecord] = []

    # 1. OpenAlex (best for ML/CS venues & preprints when OPENALEX_MAILTO is configured)
    if openalex is not None and (source.openalex_id or source.doi or source.pmid):
        ref = source.openalex_id or source.doi or (f"pmid:{source.pmid}" if source.pmid else "")
        if ref:
            try:
                oa_works = await openalex.fetch_citing_works(ref, max_citing=max_citing)
                gathered.extend(oa_works)
            except Exception:
                pass

    # 2. NIH iCite `cited_by` PMIDs -> PubMed `efetch` (with NCBI `elink` fallback)
    if pubmed is not None and source.pmid:
        cited_by_pmids = list((icite_row or {}).get("cited_by") or [])
        try:
            pm_works = await pubmed.fetch_citing_works(
                source.pmid,
                cited_by_pmids=cited_by_pmids or None,
                max_citing=max_citing,
            )
            gathered.extend(pm_works)
        except Exception:
            pass

    # 3. Europe PMC citations API (covers both PubMed MED and bioRxiv/medRxiv PPR preprints)
    if europepmc is not None and (
        source.pmid or source.doi or source.raw_metadata.get("epmc_id")
    ):
        try:
            epmc_works = await europepmc.fetch_citing_works(source, max_citing=max_citing)
            gathered.extend(epmc_works)
        except Exception:
            pass

    return deduplicate_citing_works(gathered)
