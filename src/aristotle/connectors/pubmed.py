"""PubMed (NCBI E-utilities) literature connector."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET

import httpx

from aristotle.connectors.base import (
    ConnectorResult,
    http_get_with_retry,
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

            efetch_params: dict[str, str] = {
                "db": "pubmed",
                "id": ",".join(pmids),
                "retmode": "xml",
            }
            if api_key:
                efetch_params["api_key"] = api_key
            f_resp = await http_get_with_retry(client, f"{EUTILS_BASE}/efetch.fcgi", params=efetch_params)
            sources = parse_pubmed_xml(f_resp.text)
            return ConnectorResult(sources=sources)
        except Exception as exc:
            return ConnectorResult(error=f"PubMed error: {exc}")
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
        ]
        is_retracted = any("retracted" in pt or "retraction" in pt for pt in pub_types)
        is_preprint = any("preprint" in pt for pt in pub_types)
        is_review = any(pt == "review" or "systematic review" in pt for pt in pub_types)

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
