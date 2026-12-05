"""Local file importer and generic external MCP adapter."""

from __future__ import annotations

from pathlib import Path

from aristotle.artifacts.store import (
    ArtifactStore,
    extract_pdf_text,
    parse_fasta,
    parse_pdb_metadata,
)
from aristotle.domain.models import (
    ArtifactRecord,
    SequenceRecord,
    SourceKind,
    SourceRecord,
    StructureRecord,
)


def import_local_file(
    file_path: Path,
    artifact_store: ArtifactStore,
    aim_id: str | None = None,
    note: str = "",
) -> tuple[ArtifactRecord, SourceRecord, list[SequenceRecord], list[StructureRecord]]:
    """Register a researcher-supplied file (PDF, FASTA, PDB/mmCIF, note/table) as a curated artifact and source."""
    aims = [aim_id] if aim_id else []
    art = artifact_store.put_file(
        file_path=file_path,
        curation_status="kept",
        proposed_by="human",
        reason=note or "Imported by researcher",
        aim_ids=aims,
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
        sequences = parse_fasta(raw_txt, artifact_id=art.artifact_id, aim_id=aim_id)
    elif art.kind in ("pdb", "mmcif"):
        raw_txt = stored_path.read_text(encoding="utf-8", errors="replace")
        st = parse_pdb_metadata(raw_txt, pdb_id_hint=file_path.stem[:4], artifact_id=art.artifact_id)
        structures = [st]
        full_text = f"Local structure {st.pdb_id}: method={st.method}, resolution={st.resolution_angstrom}"
    else:
        full_text = stored_path.read_text(encoding="utf-8", errors="replace")[:50000]

    src_id = f"local:{art.artifact_id[:12]}"
    art.source_id = src_id
    src = SourceRecord(
        source_id=src_id,
        work_group_id=f"work:{src_id}",
        kind=SourceKind.LOCAL_FILE,
        title=file_path.name,
        abstract=note or f"Local {art.kind} file imported by researcher ({file_path.name}).",
        full_text=full_text,
        venue="Local Workspace Artifact",
        is_peer_reviewed=False,
        fulltext_artifact_id=art.artifact_id,
        raw_metadata={"filename": file_path.name, "note": note},
    )
    return art, src, sequences, structures
