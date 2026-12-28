"""Europe PMC connector for literature discovery, citations API, OA full-text XML, and preprint-to-journal linking."""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from aristotle.connectors.base import (
    ConnectorResult,
    http_get_with_retry,
    is_non_primary_publication_type,
    make_work_group_id,
    normalize_doi,
)
from aristotle.domain.models import AuthorRef, InstitutionRef, SourceKind, SourceRecord

EPMC_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest"
NCBI_PMC_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"

_WS_RE = re.compile(r"\s+")


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _clean_inline(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _extract_pub_types(item: dict[str, Any]) -> list[str]:
    raw_types: list[str] = []
    pt_single = item.get("pubType") or item.get("citationType")
    if isinstance(pt_single, str) and pt_single.strip():
        raw_types.append(pt_single.strip().lower())
    elif isinstance(pt_single, list):
        raw_types.extend(str(x).strip().lower() for x in pt_single if str(x).strip())

    pt_list = (item.get("pubTypeList") or {}).get("pubType") or []
    if isinstance(pt_list, str) and pt_list.strip():
        raw_types.append(pt_list.strip().lower())
    elif isinstance(pt_list, list):
        raw_types.extend(str(x).strip().lower() for x in pt_list if str(x).strip())

    return list(dict.fromkeys(raw_types))


def parse_europepmc_item(item: dict[str, Any]) -> SourceRecord:
    """Convert a Europe PMC `/search` core result item into a `SourceRecord`."""
    pmid_raw = item.get("pmid")
    pmid = str(pmid_raw).strip() if pmid_raw else None
    doi = normalize_doi(item.get("doi"))
    pmcid_raw = item.get("pmcid")
    pmcid = str(pmcid_raw).strip() if pmcid_raw else None
    pub_types = _extract_pub_types(item)
    src_type = str(item.get("pubType") or "").lower()
    source_code = str(item.get("source") or "")
    epmc_id = str(item.get("id") or "")

    is_preprint = source_code == "PPR" or any("preprint" in pt for pt in pub_types) or "preprint" in src_type
    is_review = is_non_primary_publication_type(pub_types)
    is_retracted = item.get("isRetracted") == "Y" or any("retract" in pt for pt in pub_types)

    linked_journal_doi: str | None = None
    for corr in (item.get("commentCorrectionList") or {}).get("commentCorrection") or []:
        if "preprint of" in str(corr.get("type", "")).lower():
            linked_journal_doi = normalize_doi(corr.get("doi"))

    sid = f"pmid:{pmid}" if pmid else (f"doi:{doi}" if doi else f"epmc:{epmc_id}")
    year_str = str(item.get("pubYear") or "")
    pub_year = int(year_str[:4]) if year_str[:4].isdigit() else None

    authors: list[AuthorRef] = []
    for au in (item.get("authorList") or {}).get("author") or []:
        first = str(au.get("firstName") or "").strip()
        last = str(au.get("lastName") or "").strip()
        full = f"{first} {last}".strip() if (first and last) else str(au.get("fullName") or "").strip()
        if not full:
            continue
        orcid = None
        au_id = au.get("authorId", {})
        if isinstance(au_id, dict) and str(au_id.get("type", "")).upper() == "ORCID":
            orcid = str(au_id.get("value", "")).strip() or None

        aff_names: list[str] = []
        aff_txt = str(au.get("affiliation") or "").strip()
        if aff_txt:
            aff_names.append(aff_txt)
        for aff_obj in (au.get("authorAffiliationDetailsList") or {}).get("authorAffiliation") or []:
            if isinstance(aff_obj, dict):
                a_name = str(aff_obj.get("affiliation") or "").strip()
                if a_name:
                    aff_names.append(a_name)
        insts = [InstitutionRef(name=a) for a in dict.fromkeys(aff_names)]
        authors.append(AuthorRef(name=full, orcid=orcid, institutions=insts))

    kind = (
        SourceKind.PREPRINT
        if is_preprint
        else (SourceKind.REVIEW if is_review else SourceKind.PRIMARY_PAPER)
    )
    venue = str(
        item.get("journalTitle")
        or ((item.get("journalInfo") or {}).get("journal") or {}).get("title")
        or (item.get("bookOrReportDetails") or {}).get("publisher")
        or ""
    ).strip()

    return SourceRecord(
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
        venue=venue,
        pub_year=pub_year,
        authors=authors,
        is_peer_reviewed=not is_preprint,
        is_retracted=is_retracted,
        raw_metadata={
            "citedByCount": int(item.get("citedByCount") or 0),
            "linked_journal_doi": linked_journal_doi,
            "epmc_source": source_code,
            "epmc_id": epmc_id,
            "pub_type": src_type,
            "publication_types": pub_types,
        },
    )


def _parse_europepmc_citation_item(item: dict[str, Any]) -> SourceRecord:
    """Fallback parser for lightweight items returned by Europe PMC `/{source}/{id}/citations`."""
    source_code = str(item.get("source") or "").upper()
    epmc_id = str(item.get("id") or "").strip()
    pmid = epmc_id if source_code == "MED" and epmc_id.isdigit() else None
    doi = normalize_doi(item.get("doi"))
    pub_types = _extract_pub_types(item)
    is_preprint = source_code == "PPR" or any("preprint" in pt for pt in pub_types)
    is_review = is_non_primary_publication_type(pub_types)

    authors: list[AuthorRef] = []
    author_str = str(item.get("authorString") or "").strip().rstrip(".")
    if author_str:
        for raw_name in author_str.split(","):
            cleaned = raw_name.strip().rstrip(".")
            if cleaned:
                authors.append(AuthorRef(name=cleaned))

    year_str = str(item.get("pubYear") or "")
    pub_year = int(year_str[:4]) if year_str[:4].isdigit() else None
    sid = f"pmid:{pmid}" if pmid else (f"doi:{doi}" if doi else f"epmc:{epmc_id}")
    kind = (
        SourceKind.PREPRINT
        if is_preprint
        else (SourceKind.REVIEW if is_review else SourceKind.PRIMARY_PAPER)
    )
    return SourceRecord(
        source_id=sid,
        work_group_id=make_work_group_id(doi=doi, pmid=pmid, fallback_id=sid),
        kind=kind,
        pmid=pmid,
        doi=doi,
        title=str(item.get("title") or "").strip(),
        venue=str(item.get("journalAbbreviation") or item.get("journalTitle") or "").strip(),
        pub_year=pub_year,
        authors=authors,
        is_peer_reviewed=not is_preprint,
        raw_metadata={
            "citedByCount": int(item.get("citedByCount") or 0),
            "epmc_source": source_code,
            "epmc_id": epmc_id,
            "publication_types": pub_types,
        },
    )


def _render_jats_table(tbl_wrap: ET.Element) -> str:
    """Serialize a JATS `<table-wrap>` into compact, readable provenance text."""
    parts: list[str] = []
    label = ""
    caption = ""
    for child in tbl_wrap:
        tag = _strip_ns(child.tag)
        if tag == "label":
            label = _clean_inline("".join(child.itertext()))
        elif tag == "caption":
            caption = _clean_inline("".join(child.itertext()))
    header_line = " — ".join(p for p in (label, caption) if p)
    if header_line:
        parts.append(f"[Table: {header_line}]")

    rows: list[str] = []
    for el in tbl_wrap.iter():
        if _strip_ns(el.tag) == "tr":
            cells = [
                _clean_inline("".join(c.itertext()))
                for c in el
                if _strip_ns(c.tag) in ("th", "td")
            ]
            if any(cells):
                rows.append(" | ".join(cells))
    if rows:
        parts.extend(rows[:40])
    return "\n".join(parts)


def parse_jats_fulltext_xml(xml_text: str, max_chars: int = 150000) -> str:
    """Extract section-annotated full text (including tables, excluding references) from JATS/PMC XML."""
    if not xml_text or not xml_text.strip():
        return ""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""

    blocks: list[str] = []
    seen_tables: set[int] = set()

    def _collect_section(sec: ET.Element, parent_prefix: str = "") -> None:
        title_txt = ""
        for ch in sec:
            if _strip_ns(ch.tag) == "title":
                title_txt = _clean_inline("".join(ch.itertext()))
                break
        if title_txt.lower() in ("references", "bibliography", "acknowledgments", "acknowledgements"):
            return
        full_title = f"{parent_prefix} > {title_txt}" if (parent_prefix and title_txt) else (title_txt or parent_prefix)
        sec_lines: list[str] = []
        if full_title:
            sec_lines.append(f"[Section: {full_title}]")
        for ch in sec:
            ctag = _strip_ns(ch.tag)
            if ctag == "p":
                txt = _clean_inline("".join(ch.itertext()))
                if txt:
                    sec_lines.append(txt)
                for sub_tw in ch.iter():
                    if _strip_ns(sub_tw.tag) == "table-wrap" and id(sub_tw) not in seen_tables:
                        seen_tables.add(id(sub_tw))
                        t_txt = _render_jats_table(sub_tw)
                        if t_txt:
                            sec_lines.append(t_txt)
            elif ctag == "table-wrap":
                if id(ch) not in seen_tables:
                    seen_tables.add(id(ch))
                    t_txt = _render_jats_table(ch)
                    if t_txt:
                        sec_lines.append(t_txt)
            elif ctag == "fig":
                cap = next((sub for sub in ch if _strip_ns(sub.tag) == "caption"), None)
                lbl = next((sub for sub in ch if _strip_ns(sub.tag) == "label"), None)
                f_hdr = " — ".join(
                    p
                    for p in (
                        _clean_inline("".join(lbl.itertext())) if lbl is not None else "",
                        _clean_inline("".join(cap.itertext())) if cap is not None else "",
                    )
                    if p
                )
                if f_hdr:
                    sec_lines.append(f"[Figure: {f_hdr}]")
            elif ctag == "sec":
                if sec_lines:
                    blocks.append("\n".join(sec_lines))
                    sec_lines = []
                _collect_section(ch, parent_prefix=full_title)
        if sec_lines:
            blocks.append("\n".join(sec_lines))

    # Author affiliations & corresponding author notes (for provenance & affiliation filtering)
    aff_lines: list[str] = []
    for el in root.iter():
        etag = _strip_ns(el.tag)
        if etag in ("aff", "corresp"):
            txt = _clean_inline("".join(el.itertext()))
            if txt and txt not in aff_lines:
                prefix = "Corresponding: " if etag == "corresp" else "Affiliation: "
                aff_lines.append(f"{prefix}{txt}")
    if aff_lines:
        blocks.append("[Section: Author Affiliations]\n" + "\n".join(aff_lines[:20]))

    # Abstract
    for el in root.iter():
        if _strip_ns(el.tag) == "abstract":
            abs_paras = [
                _clean_inline("".join(p.itertext()))
                for p in el.iter()
                if _strip_ns(p.tag) == "p"
            ]
            abs_paras = [p for p in abs_paras if p]
            if abs_paras:
                blocks.append("[Section: Abstract]\n" + "\n".join(abs_paras))
            break

    # Body sections & top-level paragraphs/tables
    for el in root.iter():
        if _strip_ns(el.tag) == "body":
            loose_lines: list[str] = []
            for ch in el:
                ctag = _strip_ns(ch.tag)
                if ctag == "sec":
                    if loose_lines:
                        blocks.append("[Section: Body]\n" + "\n".join(loose_lines))
                        loose_lines = []
                    _collect_section(ch)
                elif ctag == "p":
                    txt = _clean_inline("".join(ch.itertext()))
                    if txt:
                        loose_lines.append(txt)
                elif ctag == "table-wrap":
                    t_txt = _render_jats_table(ch)
                    if t_txt:
                        loose_lines.append(t_txt)
            if loose_lines:
                blocks.append("[Section: Body]\n" + "\n".join(loose_lines))
            break

    # Any remaining table-wrap elements (e.g. floats-group or back/appendix tables)
    for el in root.iter():
        if _strip_ns(el.tag) == "table-wrap" and id(el) not in seen_tables:
            seen_tables.add(id(el))
            t_txt = _render_jats_table(el)
            if t_txt:
                blocks.append(t_txt)

    text = "\n\n".join(b for b in blocks if b.strip())
    return text[:max_chars]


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
            return ConnectorResult(sources=[parse_europepmc_item(item) for item in results])
        except Exception as exc:
            return ConnectorResult(error=f"EuropePMC error: {exc}")
        finally:
            if owns_client:
                await client.aclose()

    async def fetch_citing_works(
        self,
        source: SourceRecord,
        max_citing: int = 20,
    ) -> list[SourceRecord]:
        """Fetch citing works via Europe PMC Citations API (covers PubMed MED and bioRxiv/medRxiv PPR)."""
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            epmc_src = ""
            epmc_id = ""
            if source.pmid:
                epmc_src, epmc_id = "MED", str(source.pmid).replace("pmid:", "").strip()
            elif source.raw_metadata.get("epmc_source") and source.raw_metadata.get("epmc_id"):
                epmc_src = str(source.raw_metadata["epmc_source"]).strip()
                epmc_id = str(source.raw_metadata["epmc_id"]).strip()
            elif source.doi:
                norm = normalize_doi(source.doi)
                if norm:
                    lookup = await http_get_with_retry(
                        client,
                        f"{EPMC_BASE}/search",
                        params={"query": f'DOI:"{norm}"', "resultType": "lite", "pageSize": 1, "format": "json"},
                    )
                    hits = lookup.json().get("resultList", {}).get("result", [])
                    if hits:
                        epmc_src = str(hits[0].get("source") or "").strip()
                        epmc_id = str(hits[0].get("id") or "").strip()

            if not (epmc_src and epmc_id):
                return []

            c_resp = await http_get_with_retry(
                client,
                f"{EPMC_BASE}/{epmc_src}/{epmc_id}/citations",
                params={"format": "json", "page": 1, "pageSize": max_citing},
            )
            citations = c_resp.json().get("citationList", {}).get("citation", []) or []
            if not citations:
                return []

            med_ids = [
                str(c.get("id")).strip()
                for c in citations
                if str(c.get("source") or "").upper() == "MED" and str(c.get("id") or "").strip().isdigit()
            ]
            hydrated_by_pmid: dict[str, SourceRecord] = {}
            if med_ids:
                try:
                    ext_query = " OR ".join(f"EXT_ID:{mid}" for mid in dict.fromkeys(med_ids[:25]))
                    h_resp = await http_get_with_retry(
                        client,
                        f"{EPMC_BASE}/search",
                        params={
                            "query": f"({ext_query}) AND SRC:MED",
                            "resultType": "core",
                            "pageSize": min(len(med_ids), 25),
                            "format": "json",
                        },
                    )
                    for hit in h_resp.json().get("resultList", {}).get("result", []) or []:
                        rec = parse_europepmc_item(hit)
                        if rec.pmid:
                            hydrated_by_pmid[rec.pmid] = rec
                except Exception:
                    pass

            out: list[SourceRecord] = []
            for item in citations[:max_citing]:
                src_code = str(item.get("source") or "").upper()
                cid = str(item.get("id") or "").strip()
                if src_code == "MED" and cid in hydrated_by_pmid:
                    out.append(hydrated_by_pmid[cid])
                else:
                    out.append(_parse_europepmc_citation_item(item))
            return out
        except Exception:
            return []
        finally:
            if owns_client:
                await client.aclose()

    async def fetch_fulltext_xml(self, pmcid: str, max_chars: int = 150000) -> str:
        """Fetch and parse open-access full-text JATS XML from Europe PMC (with NCBI PMC fallback)."""
        clean_pmcid = str(pmcid).strip().upper()
        if not clean_pmcid:
            return ""
        if not clean_pmcid.startswith("PMC"):
            clean_pmcid = f"PMC{clean_pmcid}"

        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            try:
                resp = await http_get_with_retry(
                    client,
                    f"{EPMC_BASE}/{clean_pmcid}/fullTextXML",
                    retries=1,
                )
                parsed = parse_jats_fulltext_xml(resp.text, max_chars=max_chars)
                if parsed:
                    return parsed
            except Exception:
                pass

            # Fallback to NCBI PMC E-utilities efetch
            try:
                params: dict[str, str] = {
                    "db": "pmc",
                    "id": clean_pmcid,
                    "retmode": "xml",
                }
                api_key = os.environ.get("NCBI_API_KEY")
                if api_key:
                    params["api_key"] = api_key
                resp_ncbi = await http_get_with_retry(client, NCBI_PMC_EFETCH, params=params, retries=1)
                return parse_jats_fulltext_xml(resp_ncbi.text, max_chars=max_chars)
            except Exception:
                return ""
        finally:
            if owns_client:
                await client.aclose()
