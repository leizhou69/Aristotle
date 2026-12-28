"""PubMed (NCBI E-utilities) literature connector."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET

import httpx

from aristotle.connectors.base import (
    ConnectorResult,
    http_get_with_retry,
    is_non_primary_publication_type,
    make_work_group_id,
    normalize_doi,
)
from aristotle.domain.models import AuthorRef, InstitutionRef, SourceKind, SourceRecord

EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


class PubMedConnector:
    name = "pubmed"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._external_client = client

    async def search(self, query: str, max_results: int = 10) -> ConnectorResult:
        api_key = os.environ.get("NCBI_API_KEY")
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            esearch_params: dict[str, str | int] = {
                "db": "pubmed",
                "term": query,
                "retmax": max_results,
                "retmode": "json",
                "sort": "relevance",
            }
            if api_key:
                esearch_params["api_key"] = api_key

            s_resp = await http_get_with_retry(client, f"{EUTILS_BASE}/esearch.fcgi", params=esearch_params)
            pmids: list[str] = s_resp.json().get("esearchresult", {}).get("idlist", [])
            if not pmids:
                return ConnectorResult()

            sources = await self.fetch_by_pmids(pmids, client=client)
            return ConnectorResult(sources=sources)
        except Exception as exc:
            return ConnectorResult(error=f"PubMed error: {exc}")
        finally:
            if owns_client:
                await client.aclose()

    async def fetch_by_pmids(
        self,
        pmids: list[str],
        client: httpx.AsyncClient | None = None,
    ) -> list[SourceRecord]:
        """Batch-fetch PubMed metadata (title, authors, affiliations, publication types, abstract) via `efetch`."""
        clean = list(dict.fromkeys(str(p).replace("pmid:", "").strip() for p in pmids if str(p).strip()))
        if not clean:
            return []
        api_key = os.environ.get("NCBI_API_KEY")
        owns_client = client is None and self._external_client is None
        http_client = client or self._external_client or httpx.AsyncClient()
        out: list[SourceRecord] = []
        try:
            for start in range(0, len(clean), 100):
                batch = clean[start : start + 100]
                efetch_params: dict[str, str] = {
                    "db": "pubmed",
                    "id": ",".join(batch),
                    "retmode": "xml",
                }
                if api_key:
                    efetch_params["api_key"] = api_key
                f_resp = await http_get_with_retry(
                    http_client,
                    f"{EUTILS_BASE}/efetch.fcgi",
                    params=efetch_params,
                )
                out.extend(parse_pubmed_xml(f_resp.text))
            return out
        except Exception:
            return out
        finally:
            if owns_client:
                await http_client.aclose()

    async def fetch_citing_pmids_elink(
        self,
        pmid: str,
        max_citing: int = 20,
        client: httpx.AsyncClient | None = None,
    ) -> list[str]:
        """Retrieve citing PMIDs via NCBI E-utilities `elink` (`pubmed_pubmed_citedin`)."""
        clean_pmid = str(pmid).replace("pmid:", "").strip()
        if not clean_pmid:
            return []
        api_key = os.environ.get("NCBI_API_KEY")
        owns_client = client is None and self._external_client is None
        http_client = client or self._external_client or httpx.AsyncClient()
        try:
            params: dict[str, str] = {
                "dbfrom": "pubmed",
                "linkname": "pubmed_pubmed_citedin",
                "id": clean_pmid,
                "retmode": "json",
            }
            if api_key:
                params["api_key"] = api_key
            resp = await http_get_with_retry(http_client, f"{EUTILS_BASE}/elink.fcgi", params=params)
            data = resp.json()
            pmids: list[str] = []
            for ls in data.get("linksets") or []:
                for ldb in ls.get("linksetdbs") or []:
                    if ldb.get("linkname") == "pubmed_pubmed_citedin":
                        for link in ldb.get("links") or []:
                            val = str(link).strip()
                            if val and val != clean_pmid:
                                pmids.append(val)
            return list(dict.fromkeys(pmids))[:max_citing]
        except Exception:
            return []
        finally:
            if owns_client:
                await http_client.aclose()

    async def fetch_citing_works(
        self,
        pmid: str,
        cited_by_pmids: list[str] | None = None,
        max_citing: int = 20,
    ) -> list[SourceRecord]:
        """Fetch citing PubMed works using NIH iCite `cited_by` PMIDs (or NCBI `elink` fallback) + PubMed `efetch`."""
        clean_pmid = str(pmid).replace("pmid:", "").strip()
        if not clean_pmid:
            return []
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            target_pmids = [
                str(p).replace("pmid:", "").strip()
                for p in (cited_by_pmids or [])
                if str(p).replace("pmid:", "").strip() and str(p).replace("pmid:", "").strip() != clean_pmid
            ]
            if not target_pmids:
                target_pmids = await self.fetch_citing_pmids_elink(
                    clean_pmid,
                    max_citing=max_citing,
                    client=client,
                )
            if not target_pmids:
                return []
            return await self.fetch_by_pmids(target_pmids[:max_citing], client=client)
        except Exception:
            return []
        finally:
            if owns_client:
                await client.aclose()


def parse_pubmed_xml(xml_text: str) -> list[SourceRecord]:
    root = ET.fromstring(xml_text)
    records: list[SourceRecord] = []
    for article in root.findall(".//PubmedArticle"):
        pmid = (article.findtext(".//MedlineCitation/PMID") or "").strip()
        if not pmid:
            continue
        title = "".join(article.find(".//ArticleTitle").itertext()).strip() if article.find(".//ArticleTitle") is not None else ""
        abs_parts: list[str] = []
        for ab_el in article.findall(".//Abstract/AbstractText"):
            label = ab_el.attrib.get("Label")
            txt = "".join(ab_el.itertext()).strip()
            if txt:
                abs_parts.append(f"{label}: {txt}" if label else txt)
        abstract = "\n".join(abs_parts)

        venue = (article.findtext(".//Journal/Title") or "").strip()
        year_txt = (
            article.findtext(".//JournalIssue/PubDate/Year")
            or article.findtext(".//ArticleDate/Year")
            or ""
        ).strip()
        pub_year = int(year_txt[:4]) if year_txt[:4].isdigit() else None

        doi: str | None = None
        pmcid: str | None = None
        for aid in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
            id_type = aid.attrib.get("IdType", "")
            val = (aid.text or "").strip()
            if id_type == "doi" and val:
                doi = normalize_doi(val)
            elif id_type == "pmc" and val:
                pmcid = val

        pub_types = [
            (pt.text or "").strip().lower()
            for pt in article.findall(".//PublicationTypeList/PublicationType")
            if (pt.text or "").strip()
        ]
        is_retracted = any("retracted" in pt or "retraction" in pt for pt in pub_types)
        is_preprint = any("preprint" in pt for pt in pub_types)
        is_review = is_non_primary_publication_type(pub_types)

        kind = (
            SourceKind.PREPRINT
            if is_preprint
            else (SourceKind.REVIEW if is_review else SourceKind.PRIMARY_PAPER)
        )

        authors: list[AuthorRef] = []
        for au in article.findall(".//AuthorList/Author"):
            last = (au.findtext("LastName") or "").strip()
            fore = (au.findtext("ForeName") or au.findtext("Initials") or "").strip()
            collective = (au.findtext("CollectiveName") or "").strip()
            full_name = f"{fore} {last}".strip() if last else collective
            if not full_name:
                continue
            orcid = None
            for ident in au.findall("Identifier"):
                if ident.attrib.get("Source", "").upper() == "ORCID" and ident.text:
                    orcid = ident.text.strip().split("/")[-1]
            insts = [
                InstitutionRef(name=(aff.text or "").strip())
                for aff in au.findall(".//AffiliationInfo/Affiliation")
                if (aff.text or "").strip()
            ]
            authors.append(AuthorRef(name=full_name, orcid=orcid, institutions=insts))

        records.append(
            SourceRecord(
                source_id=f"pmid:{pmid}",
                work_group_id=make_work_group_id(doi=doi, pmid=pmid, fallback_id=pmid),
                kind=kind,
                pmid=pmid,
                doi=doi,
                pmcid=pmcid,
                title=title,
                abstract=abstract,
                venue=venue,
                pub_year=pub_year,
                authors=authors,
                is_peer_reviewed=not is_preprint,
                is_retracted=is_retracted,
                url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                raw_metadata={"publication_types": pub_types},
            )
        )
    return records
