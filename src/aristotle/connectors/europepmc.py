"""Europe PMC connector for literature discovery, OA full-text XML, and preprint-to-journal linking."""

from __future__ import annotations

import httpx

from aristotle.connectors.base import (
    ConnectorResult,
    http_get_with_retry,
    make_work_group_id,
    normalize_doi,
)
from aristotle.domain.models import AuthorRef, InstitutionRef, SourceKind, SourceRecord

EPMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"


class EuropePMCConnector:
    name = "europepmc"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._external_client = client

    async def search(self, query: str, max_results: int = 10) -> ConnectorResult:
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            resp = await http_get_with_retry(
                client,
                f"{EPMC_BASE}/search",
                params={
                    "query": query,
                    "resultType": "core",
                    "pageSize": max_results,
                    "format": "json",
                },
            )
            results = resp.json().get("resultList", {}).get("result", [])
            sources: list[SourceRecord] = []
            for item in results:
                pmid = item.get("pmid")
                doi = normalize_doi(item.get("doi"))
                pmcid = item.get("pmcid")
                src_type = str(item.get("pubType") or "").lower()
                source_code = str(item.get("source") or "")
                is_preprint = source_code == "PPR" or "preprint" in src_type
                is_review = "review" in src_type
                is_retracted = item.get("isRetracted") == "Y" or "retracted" in src_type

                # Link preprint to published journal version if Europe PMC provides commentCorrectionList
                linked_journal_doi: str | None = None
                for corr in item.get("commentCorrectionList", {}).get("commentCorrection", []):
                    if "preprint of" in str(corr.get("type", "")).lower():
                        linked_journal_doi = normalize_doi(corr.get("doi"))

                sid = f"pmid:{pmid}" if pmid else (f"doi:{doi}" if doi else f"epmc:{item.get('id')}")
                year_str = str(item.get("pubYear") or "")
                pub_year = int(year_str) if year_str.isdigit() else None

                authors: list[AuthorRef] = []
                for au in item.get("authorList", {}).get("author", []):
                    full = str(au.get("fullName") or "").strip()
                    if not full:
                        continue
                    orcid = None
                    au_id = au.get("authorId", {})
                    if isinstance(au_id, dict) and str(au_id.get("type", "")).upper() == "ORCID":
                        orcid = str(au_id.get("value", "")).strip() or None
                    aff_txt = str(au.get("affiliation") or "").strip()
                    insts = [InstitutionRef(name=aff_txt)] if aff_txt else []
                    authors.append(AuthorRef(name=full, orcid=orcid, institutions=insts))

                kind = (
                    SourceKind.PREPRINT
                    if is_preprint
                    else (SourceKind.REVIEW if is_review else SourceKind.PRIMARY_PAPER)
                )
                sources.append(
                    SourceRecord(
                        source_id=sid,
                        work_group_id=make_work_group_id(
                            doi=doi,
                            pmid=pmid,
                            linked_journal_doi=linked_journal_doi,
                            fallback_id=sid,
                        ),
                        kind=kind,
                        pmid=pmid,
                        doi=doi,
                        pmcid=pmcid,
                        title=str(item.get("title") or "").strip(),
                        abstract=str(item.get("abstractText") or "").strip(),
                        venue=str(item.get("journalTitle") or item.get("bookOrReportDetails", {}).get("publisher") or ""),
                        pub_year=pub_year,
                        authors=authors,
                        is_peer_reviewed=not is_preprint,
                        is_retracted=is_retracted,
                        raw_metadata={
                            "citedByCount": int(item.get("citedByCount") or 0),
                            "linked_journal_doi": linked_journal_doi,
                        },
                    )
                )
            return ConnectorResult(sources=sources)
        except Exception as exc:
            return ConnectorResult(error=f"EuropePMC error: {exc}")
        finally:
            if owns_client:
                await client.aclose()
