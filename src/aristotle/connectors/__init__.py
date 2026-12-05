"""Connectors package exports and factory."""

from __future__ import annotations

import httpx

from aristotle.connectors.base import ConnectorResult, SourceConnector
from aristotle.connectors.europepmc import EuropePMCConnector
from aristotle.connectors.local_mcp import import_local_file
from aristotle.connectors.ncbi import NCBIConnector
from aristotle.connectors.openalex_icite import ICiteConnector, OpenAlexConnector
from aristotle.connectors.pubmed import PubMedConnector
from aristotle.connectors.uniprot_pdb import RCSBPDBConnector, UniProtConnector


def build_connector_map(client: httpx.AsyncClient | None = None) -> dict[str, SourceConnector]:
    return {
        "pubmed": PubMedConnector(client=client),
        "ncbi": NCBIConnector(db="protein", client=client),
        "ncbi_gene": NCBIConnector(db="gene", client=client),
        "ncbi_nuccore": NCBIConnector(db="nuccore", client=client),
        "europepmc": EuropePMCConnector(client=client),
        "openalex": OpenAlexConnector(client=client),
        "uniprot": UniProtConnector(client=client),
        "pdb": RCSBPDBConnector(client=client),
    }


__all__ = [
    "ConnectorResult",
    "EuropePMCConnector",
    "ICiteConnector",
    "NCBIConnector",
    "OpenAlexConnector",
    "PubMedConnector",
    "RCSBPDBConnector",
    "SourceConnector",
    "UniProtConnector",
    "build_connector_map",
    "import_local_file",
]
