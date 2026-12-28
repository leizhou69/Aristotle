"""Local file importer and generic external MCP adapter."""

from __future__ import annotations

import re
from pathlib import Path

from aristotle.artifacts.store import (
    ArtifactStore,
    extract_pdf_text,
    parse_fasta,
    parse_pdb_metadata,
)
from aristotle.connectors.base import make_work_group_id, normalize_doi
from aristotle.domain.models import (
    ArtifactRecord,
    SequenceRecord,
    SourceKind,
    SourceRecord,
    StructureRecord,
)

_PMID_RE = re.compile(r"\bPMID[:\s#]*([0-9]{6,9})\b", re.IGNORECASE)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;)\]>\"']+)", re.IGNORECASE)


def _extract_pmid_doi(note: str, text_head: str) -> tuple[str | None, str | None]:
    pmid_m = _PMID_RE.search(note) or _PMID_RE.search(text_head)
    pmid = pmid_m.group(1) if pmid_m else None

    doi_m = _DOI_RE.search(note) or _DOI_RE.search(text_head)
    doi: str | None = None
    if doi_m:
        raw_doi = doi_m.group(1).rstrip(".,;:")
        doi = normalize_doi(raw_doi)
    return pmid, doi


def import_local_file(
    file_path: Path,
    artifact_store: ArtifactStore,
    aim_id: str | None = None,
    aim_ids: list[str] | None = None,
    note: str = "",
) -> tuple[ArtifactRecord, SourceRecord, list[SequenceRecord], list[StructureRecord]]:
    """Register a researcher-supplied file (PDF, FASTA, PDB/mmCIF, note/table) as a curated artifact and source."""
    merged_aims: list[str] = []
    for raw in [*(aim_ids or []), *([aim_id] if aim_id else [])]:
        for part in str(raw).split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in merged_aims:
                merged_aims.append(cleaned)

    primary_aim = merged_aims[0] if merged_aims else None
    art = artifact_store.put_file(
        file_path=file_path,
        curation_status="kept",
        proposed_by="human",
        reason=note or "Imported by researcher",
        aim_ids=merged_aims,
    )
    stored_path = artifact_store.resolve_path(art.rel_path)

    full_text = ""
    sequences: list[SequenceRecord] = []
    structures: list[StructureRecord] = []

    if art.kind == "pdf":
        full_text = extract_pdf_text(stored_path)
    elif art.kind == "fasta":
        raw_txt = stored_path.read_text(encoding="utf-8", errors="replace")
        full_text = raw_txt
        sequences = parse_fasta(raw_txt, artifact_id=art.artifact_id, aim_id=primary_aim)
    elif art.kind in ("pdb", "mmcif"):
        raw_txt = stored_path.read_text(encoding="utf-8", errors="replace")
        st = parse_pdb_metadata(raw_txt, pdb_id_hint=file_path.stem[:4], artifact_id=art.artifact_id)
        structures = [st]
        full_text = f"Local structure {st.pdb_id}: method={st.method}, resolution={st.resolution_angstrom}"
    else:
        full_text = stored_path.read_text(encoding="utf-8", errors="replace")[:50000]

    pmid, doi = _extract_pmid_doi(note, full_text[:4000])
    is_preprint_doi = bool(doi and (doi.startswith("10.1101/") or doi.startswith("10.64898/")))
    is_peer_reviewed = bool(pmid) and not is_preprint_doi

    src_id = f"local:{art.artifact_id[:12]}"
    art.source_id = src_id
    src = SourceRecord(
        source_id=src_id,
        work_group_id=make_work_group_id(doi=doi, pmid=pmid, fallback_id=src_id),
        kind=SourceKind.LOCAL_FILE,
        pmid=pmid,
        doi=doi,
        title=file_path.stem if art.kind == "pdf" else file_path.name,
        abstract=note or f"Local {art.kind} file imported by researcher ({file_path.name}).",
        full_text=full_text,
        venue="Local Workspace Artifact",
        is_peer_reviewed=is_peer_reviewed,
        fulltext_artifact_id=art.artifact_id,
        raw_metadata={
            "filename": file_path.name,
            "note": note,
            "aim_ids": merged_aims,
            "full_text_chars": len(full_text),
        },
    )
    return art, src, sequences, structures
