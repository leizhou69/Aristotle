"""NCBI Sequence & Gene connector (`protein`, `nuccore`, `gene`) via E-utilities."""

from __future__ import annotations

import os

import httpx

from aristotle.artifacts.store import parse_fasta
from aristotle.connectors.base import ConnectorResult, http_get_with_retry
from aristotle.domain.models import SequenceRecord, SourceKind, SourceRecord

EUTILS_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


class NCBIConnector:
    """Queries NCBI `gene` and `protein`/`nuccore` databases for RefSeq/GenBank records and sequences."""

    name = "ncbi"

    def __init__(self, db: str = "protein", client: httpx.AsyncClient | None = None) -> None:
        self.db = db
        self._external_client = client

    async def search(self, query: str, max_results: int = 8) -> ConnectorResult:
        api_key = os.environ.get("NCBI_API_KEY")
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient()
        try:
            params: dict[str, str | int] = {
                "db": self.db,
                "term": query,
                "retmax": max_results,
                "retmode": "json",
            }
            if api_key:
                params["api_key"] = api_key

            s_resp = await http_get_with_retry(client, f"{EUTILS_BASE}/esearch.fcgi", params=params)
            ids: list[str] = s_resp.json().get("esearchresult", {}).get("idlist", [])
            if not ids:
                return ConnectorResult()

            sum_params: dict[str, str] = {
                "db": self.db,
                "id": ",".join(ids),
                "retmode": "json",
            }
            if api_key:
                sum_params["api_key"] = api_key
            sum_resp = await http_get_with_retry(client, f"{EUTILS_BASE}/esummary.fcgi", params=sum_params)
            sum_json = sum_resp.json().get("result", {})

            sources: list[SourceRecord] = []
            sequences: list[SequenceRecord] = []

            if self.db in ("protein", "nuccore"):
                fa_params: dict[str, str] = {
                    "db": self.db,
                    "id": ",".join(ids),
                    "rettype": "fasta",
                    "retmode": "text",
                }
                if api_key:
                    fa_params["api_key"] = api_key
                fa_resp = await http_get_with_retry(client, f"{EUTILS_BASE}/efetch.fcgi", params=fa_params)
                sequences = parse_fasta(fa_resp.text)
                for seq in sequences:
                    seq.seq_id = f"ncbi:{seq.accession}"
                    seq.reviewed = seq.accession.startswith(("NP_", "NM_", "NR_", "YP_"))

            seq_by_acc = {s.accession.split(".")[0]: s for s in sequences}

            for uid in ids:
                item = sum_json.get(uid)
                if not isinstance(item, dict):
                    continue
                accession = str(item.get("accessionversion") or item.get("name") or uid)
                title = str(item.get("title") or item.get("description") or accession)
                organism = str(item.get("organism") or "")
                summary_txt = str(item.get("summary") or "")
                seq_obj = seq_by_acc.get(accession.split(".")[0])
                body = (
                    f"NCBI {self.db} accession {accession}. Title: {title}. "
                    f"Organism: {organism}. {summary_txt}".strip()
                )
                if seq_obj:
                    body += f"\nLength: {seq_obj.length} ({seq_obj.alphabet})."
                sources.append(
                    SourceRecord(
                        source_id=f"ncbi:{accession}",
                        work_group_id=f"work:ncbi:{accession}",
                        kind=SourceKind.NCBI_RECORD,
                        accession=accession,
                        title=f"{accession} — {title}",
                        abstract=body,
                        venue=f"NCBI {self.db}",
                        is_peer_reviewed=accession.startswith(("NP_", "NM_", "NG_")),
                        url=f"https://www.ncbi.nlm.nih.gov/{self.db}/{uid}",
                        raw_metadata={"uid": uid, "db": self.db, "organism": organism},
                    )
                )
            return ConnectorResult(sources=sources, sequences=sequences)
        except Exception as exc:
            return ConnectorResult(error=f"NCBI ({self.db}) error: {exc}")
        finally:
            if owns_client:
                await client.aclose()
