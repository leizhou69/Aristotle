"""Content-addressed artifact store (with optional cross-project read-through cache) and scientific file parsers."""

from __future__ import annotations

import hashlib
import mimetypes
import re
import shutil
from pathlib import Path
from typing import Any

from aristotle.domain.models import ArtifactRecord, SequenceRecord, StructureRecord


class ArtifactStore:
    """Manages `<workspace>/artifacts/sha256/ab/cd/<sha256><ext>` with optional machine-wide cache."""

    def __init__(self, artifacts_dir: Path, shared_cache_dir: Path | None = None) -> None:
        self.artifacts_dir = artifacts_dir
        self.shared_cache_dir = shared_cache_dir

    def _bucket_rel_path(self, sha256_hex: str, suffix: str) -> Path:
        clean_suffix = suffix if suffix.startswith(".") or not suffix else f".{suffix}"
        return Path("sha256") / sha256_hex[:2] / sha256_hex[2:4] / f"{sha256_hex}{clean_suffix}"

    def put_bytes(
        self,
        data: bytes,
        filename: str,
        kind: str,
        source_id: str | None = None,
        curation_status: str = "proposed",
        proposed_by: str = "human",
        reason: str = "",
        aim_ids: list[str] | None = None,
    ) -> ArtifactRecord:
        sha256_hex = hashlib.sha256(data).hexdigest()
        suffix = Path(filename).suffix.lower()
        bucket_rel = self._bucket_rel_path(sha256_hex, suffix)
        dest = self.artifacts_dir / bucket_rel
        dest.parent.mkdir(parents=True, exist_ok=True)

        if not dest.exists():
            if self.shared_cache_dir is not None:
                cache_path = self.shared_cache_dir / bucket_rel
                if cache_path.is_file():
                    shutil.copy2(cache_path, dest)
                else:
                    dest.write_bytes(data)
                    try:
                        cache_path.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(dest, cache_path)
                    except OSError:
                        pass
            else:
                dest.write_bytes(data)

        media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        rel_workspace_path = str(Path("artifacts") / bucket_rel)
        return ArtifactRecord(
            artifact_id=sha256_hex,
            kind=kind,
            filename=filename,
            media_type=media_type,
            size_bytes=len(data),
            rel_path=rel_workspace_path,
            source_id=source_id,
            curation_status=curation_status,
            proposed_by=proposed_by,
            reason=reason,
            aim_ids=list(aim_ids or []),
        )

    def put_file(
        self,
        file_path: Path,
        kind: str | None = None,
        source_id: str | None = None,
        curation_status: str = "kept",
        proposed_by: str = "human",
        reason: str = "",
        aim_ids: list[str] | None = None,
    ) -> ArtifactRecord:
        data = file_path.read_bytes()
        inferred_kind = kind or _infer_artifact_kind(file_path.name)
        return self.put_bytes(
            data=data,
            filename=file_path.name,
            kind=inferred_kind,
            source_id=source_id,
            curation_status=curation_status,
            proposed_by=proposed_by,
            reason=reason,
            aim_ids=aim_ids,
        )

    def resolve_path(self, rel_path: str) -> Path:
        workspace_root = self.artifacts_dir.parent
        return workspace_root / rel_path


def _infer_artifact_kind(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    mapping = {
        ".pdf": "pdf",
        ".xml": "xml",
        ".fasta": "fasta",
        ".fa": "fasta",
        ".faa": "fasta",
        ".fna": "fasta",
        ".pdb": "pdb",
        ".cif": "mmcif",
        ".mmcif": "mmcif",
        ".tsv": "table",
        ".csv": "table",
        ".md": "note",
        ".txt": "note",
    }
    return mapping.get(ext, "binary")


_OS_RE = re.compile(r"OS=([^=]+?)(?:\s+[A-Z]{2}=|$)")
_OX_RE = re.compile(r"OX=(\d+)")
_UNIPROT_HDR_RE = re.compile(r"^(sp|tr)\|([A-Za-z0-9_-]+)\|([^\s]+)\s*(.*)$")


def parse_fasta(
    fasta_text: str,
    artifact_id: str | None = None,
    aim_id: str | None = None,
) -> list[SequenceRecord]:
    """Parse one or more FASTA entries into structured `SequenceRecord` rows."""
    records: list[SequenceRecord] = []
    header: str | None = None
    seq_chunks: list[str] = []

    def _flush() -> None:
        if not header:
            return
        residues = "".join(seq_chunks).upper()
        alphabet = (
            "dna"
            if residues and set(residues).issubset(set("ACGTN"))
            else ("rna" if residues and set(residues).issubset(set("ACGUN")) else "protein")
        )
        m_up = _UNIPROT_HDR_RE.match(header)
        if m_up:
            db_tag, acc, entry_name, rest = m_up.groups()
            reviewed = db_tag == "sp"
            seq_id = f"uniprot:{acc}"
            os_match = _OS_RE.search(rest)
            ox_match = _OX_RE.search(rest)
            organism = os_match.group(1).strip() if os_match else ""
            taxid = int(ox_match.group(1)) if ox_match else None
            name = entry_name
        else:
            parts = header.split(None, 1)
            acc = parts[0]
            name = parts[1] if len(parts) > 1 else acc
            reviewed = False
            organism = ""
            taxid = None
            seq_id = f"seq:{acc}"

        records.append(
            SequenceRecord(
                seq_id=seq_id,
                artifact_id=artifact_id,
                aim_id=aim_id,
                accession=acc,
                reviewed=reviewed,
                name=name,
                organism=organism,
                taxid=taxid,
                alphabet=alphabet,
                length=len(residues),
                residues=residues,
            )
        )

    for raw_line in fasta_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(">"):
            _flush()
            header = line[1:].strip()
            seq_chunks = []
        else:
            seq_chunks.append(re.sub(r"\s+", "", line))
    _flush()
    return records


def parse_pdb_metadata(
    pdb_text: str,
    pdb_id_hint: str = "",
    artifact_id: str | None = None,
) -> StructureRecord:
    """Extract experimental method, resolution, and PDB ID from PDB or mmCIF text."""
    pdb_id = pdb_id_hint.upper()
    method = ""
    resolution: float | None = None
    uniprot_ids: list[str] = []

    for line in pdb_text.splitlines()[:500]:
        if line.startswith("HEADER") and not pdb_id and len(line) >= 66:
            pdb_id = line[62:66].strip().upper()
        elif line.startswith("EXPDTA"):
            method = line[6:].strip()
        elif line.startswith("REMARK   2 RESOLUTION."):
            m = re.search(r"([0-9]+\.[0-9]+)\s+ANGSTROMS", line)
            if m:
                resolution = float(m.group(1))
        elif line.startswith("DBREF") and "UNP" in line:
            tokens = line.split()
            for i, tok in enumerate(tokens):
                if tok == "UNP" and i + 1 < len(tokens):
                    uniprot_ids.append(tokens[i + 1])
        elif line.startswith("_entry.id") and not pdb_id:
            parts = line.split()
            if len(parts) >= 2:
                pdb_id = parts[1].strip().upper()
        elif line.startswith("_exptl.method") and not method:
            m = re.search(r"['\"]([^'\"]+)['\"]", line)
            if m:
                method = m.group(1)
        elif line.startswith("_refine.ls_d_res_high") and resolution is None:
            parts = line.split()
            if len(parts) >= 2:
                try:
                    resolution = float(parts[1])
                except ValueError:
                    pass

    return StructureRecord(
        pdb_id=pdb_id or "UNKNOWN",
        artifact_id=artifact_id,
        method=method,
        resolution_angstrom=resolution,
        uniprot_ids=sorted(set(uniprot_ids)),
        meta={},
    )


_PDF_SECTION_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+)?"
    r"(Abstract|Summary|Introduction|Background|Results|Results\s+and\s+Discussion|"
    r"Discussion|Conclusion|Conclusions|Methods|Materials\s+and\s+Methods|"
    r"Experimental(?:\s+Section|\s+Procedures)?|Supporting\s+Information|"
    r"Supplementary(?:\s+Information|\s+Methods|\s+Materials)?|"
    r"Data\s+Availability|Code\s+Availability|Acknowledgements?|References|Bibliography)\s*$",
    re.IGNORECASE,
)
_LINE_HYPHEN_RE = re.compile(r"([A-Za-z])-\s*\n\s*([a-z])")


def _detect_pdf_section(page_text: str, current_section: str) -> str:
    """Detect the dominant section heading on a PDF page, falling back to `current_section`."""
    detected = current_section
    for raw_line in page_text.splitlines():
        line = raw_line.strip()
        if not line or len(line) > 80:
            continue
        m = _PDF_SECTION_RE.match(line)
        if m:
            detected = m.group(1).strip()
            break
    return detected


def extract_pdf_text(pdf_path: Path, max_chars: int = 250000) -> str:
    """Extract plain text from a PDF with `[Page N | Section: ...]` provenance markers using `pypdf`."""
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]

        reader = PdfReader(str(pdf_path))
        pages: list[str] = []
        current_section = "Front Matter"
        total_len = 0
        for idx, page in enumerate(reader.pages, start=1):
            raw_txt = page.extract_text() or ""
            txt = _LINE_HYPHEN_RE.sub(r"\1\2", raw_txt).strip()
            if not txt:
                continue
            current_section = _detect_pdf_section(txt, current_section)
            banner = f"[Page {idx} | Section: {current_section}]"
            block = f"{banner}\n{txt}"
            pages.append(block)
            total_len += len(block) + 2
            if total_len >= max_chars:
                break
        return "\n\n".join(pages)[:max_chars]
    except ImportError:
        return ""


def serialize_evidence_card(
    claim_id: str,
    aim_id: str,
    source_id: str,
    title: str,
    tier_badge: str,
    quote: str,
    locator: str,
    statement: str,
    quality_meta: dict[str, Any],
) -> str:
    """Render a scoped `{specific_evidence}.md` card inside a Sub-Aim directory."""
    cites = quality_meta.get("citation_count", 0)
    rcr = quality_meta.get("nih_rcr")
    indep = quality_meta.get("independent_citing_groups", 0)
    rcr_str = f"{rcr:.2f}" if isinstance(rcr, (int, float)) else "n/a"
    return (
        "---\n"
        f"claim_id: {claim_id}\n"
        f"aim_id: {aim_id}\n"
        f"source_id: {source_id}\n"
        f"citation_count: {cites}\n"
        f"nih_rcr: {rcr_str}\n"
        f"independent_citing_groups: {indep}\n"
        "---\n"
        f"# Evidence Card — `{source_id}`\n\n"
        f"**Source:** {title}\n\n"
        f"**Quality:** {tier_badge} · Citations: {cites} · NIH RCR: {rcr_str} · Independent citing groups: {indep}\n\n"
        f"## Extracted Claim (`{claim_id}`)\n"
        f"{statement}\n\n"
        f"## Verified Quote ({locator})\n"
        f"> {quote}\n"
    )
