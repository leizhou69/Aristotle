"""UniProt REST and RCSB PDB connectors for curated protein sequences, annotations, and 3D structures."""

from __future__ import annotations

from typing import Any

import httpx

from aristotle.connectors.base import ConnectorResult, http_get_with_retry
from aristotle.domain.models import SequenceRecord, SourceKind, SourceRecord, StructureRecord

UNIPROT_BASE = "https://rest.uniprot.org/uniprotkb"
RCSB_SEARCH_URL = "https://search.rcsb.org/rcsbsearch/v2/query"
RCSB_DATA_BASE = "https://data.rcsb.org/rest/v1/core/entry"


class UniProtConnector:
    name = "uniprot"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._external_client = client

    async def search(self, query: str, max_results: int = 8) -> ConnectorResult:
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            resp = await http_get_with_retry(
                client,
                f"{UNIPROT_BASE}/search",
                params={"query": query, "size": max_results, "format": "json"},
            )
            entries = resp.json().get("results", [])
            sources: list[SourceRecord] = []
            sequences: list[SequenceRecord] = []

            for ent in entries:
                acc = str(ent.get("primaryAccession") or "")
                if not acc:
                    continue
                entry_type = str(ent.get("entryType") or "")
                reviewed = "swiss-prot" in entry_type.lower() or "reviewed (swiss-prot)" in entry_type.lower()
                uni_id = str(ent.get("uniProtkbId") or acc)
                prot_name = (
                    (((ent.get("proteinDescription") or {}).get("recommendedName") or {}).get("fullName") or {}).get("value")
                    or uni_id
                )
                org_obj = ent.get("organism") or {}
                organism = str(org_obj.get("scientificName") or "")
                taxid = org_obj.get("taxonId")

                func_texts: list[str] = []
                for comm in ent.get("comments") or []:
                    if comm.get("commentType") == "FUNCTION":
                        for t in comm.get("texts") or []:
                            if t.get("value"):
                                func_texts.append(str(t["value"]))

                features: list[dict[str, Any]] = []
                for feat in (ent.get("features") or [])[:25]:
                    loc = feat.get("location") or {}
                    start = (loc.get("start") or {}).get("value")
                    end = (loc.get("end") or {}).get("value")
                    features.append(
                        {
                            "type": feat.get("type"),
                            "description": feat.get("description"),
                            "start": start,
                            "end": end,
                        }
                    )

                seq_block = ent.get("sequence") or {}
                residues = str(seq_block.get("value") or "")
                length = int(seq_block.get("length") or len(residues))

                summary_text = (
                    f"UniProt {acc} ({'Swiss-Prot Reviewed' if reviewed else 'TrEMBL Unreviewed'}): "
                    f"{prot_name} [{organism}]. Length: {length} aa. "
                    + (" ".join(func_texts) if func_texts else "")
                ).strip()

                sources.append(
                    SourceRecord(
                        source_id=f"uniprot:{acc}",
                        work_group_id=f"work:uniprot:{acc}",
                        kind=SourceKind.UNIPROT,
                        accession=acc,
                        title=f"UniProt {acc} — {prot_name} ({organism})",
                        abstract=summary_text,
                        venue="UniProtKB/Swiss-Prot" if reviewed else "UniProtKB/TrEMBL",
                        is_peer_reviewed=reviewed,
                        url=f"https://www.uniprot.org/uniprotkb/{acc}/entry",
                        raw_metadata={"reviewed": reviewed, "taxid": taxid, "uniProtkbId": uni_id},
                    )
                )
                sequences.append(
                    SequenceRecord(
                        seq_id=f"uniprot:{acc}",
                        accession=acc,
                        reviewed=reviewed,
                        name=str(prot_name),
                        organism=organism,
                        taxid=int(taxid) if isinstance(taxid, int) else None,
                        alphabet="protein",
                        length=length,
                        residues=residues,
                        features={"items": features},
                    )
                )
            return ConnectorResult(sources=sources, sequences=sequences)
        except Exception as exc:
            return ConnectorResult(error=f"UniProt error: {exc}")
        finally:
            if owns_client:
                await client.aclose()


class RCSBPDBConnector:
    name = "pdb"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._external_client = client

    async def search(self, query: str, max_results: int = 6) -> ConnectorResult:
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            payload = {
                "query": {
                    "type": "terminal",
                    "service": "full_text",
                    "parameters": {"value": query},
                },
                "return_type": "entry",
                "request_options": {"paginate": {"start": 0, "rows": max_results}},
            }
            s_resp = await client.post(RCSB_SEARCH_URL, json=payload, timeout=20.0)
            if s_resp.status_code == 204:
                return ConnectorResult()
            s_resp.raise_for_status()
            pdb_ids = [str(r.get("identifier") or "").upper() for r in s_resp.json().get("result_set", [])]

            sources: list[SourceRecord] = []
            structures: list[StructureRecord] = []
            for pid in pdb_ids:
                if not pid:
                    continue
                e_resp = await http_get_with_retry(client, f"{RCSB_DATA_BASE}/{pid}")
                edata = e_resp.json()
                title = str((edata.get("struct") or {}).get("title") or pid).strip()
                exptl = edata.get("exptl") or [{}]
                method = str(exptl[0].get("method") or "")
                info = edata.get("rcsb_entry_info") or {}
                res_list = info.get("resolution_combined") or []
                resolution = float(res_list[0]) if res_list and res_list[0] is not None else None
                cite = (edata.get("rcsb_primary_citation") or {})
                pmid = str(cite.get("pdbx_database_id_pub_med") or "") or None
                doi = str(cite.get("pdbx_database_id_doi") or "").lower() or None
                year = cite.get("year")

                res_str = f"{resolution:.2f} Å" if resolution is not None else "n/a"
                abstract = (
                    f"PDB {pid}: {title}. Experimental method: {method}. "
                    f"Resolution: {res_str}."
                )
                sources.append(
                    SourceRecord(
                        source_id=f"pdb:{pid}",
                        work_group_id=f"work:pdb:{pid}",
                        kind=SourceKind.PDB,
                        accession=pid,
                        pmid=pmid,
                        doi=doi,
                        title=f"PDB {pid} — {title}",
                        abstract=abstract,
                        venue="RCSB PDB",
                        pub_year=int(year) if isinstance(year, int) else None,
                        is_peer_reviewed=True,
                        url=f"https://www.rcsb.org/structure/{pid}",
                        raw_metadata={"method": method, "resolution_angstrom": resolution},
                    )
                )
                structures.append(
                    StructureRecord(
                        pdb_id=pid,
                        method=method,
                        resolution_angstrom=resolution,
                        meta={"title": title, "pmid": pmid, "doi": doi},
                    )
                )
            return ConnectorResult(sources=sources, structures=structures)
        except Exception as exc:
            return ConnectorResult(error=f"RCSB PDB error: {exc}")
        finally:
            if owns_client:
                await client.aclose()
