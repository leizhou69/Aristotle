"""Multi-project workspace initialization, global skill installer, and integrity linter."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from aristotle.aims import ensure_aim_folder_tree, find_orphaned_aim_dirs, load_aims_file
from aristotle.config import WorkspaceConfig, load_workspace_config
from aristotle.domain.models import EvidenceTier, SourceKind, SourceRecord
from aristotle.quality import (
    check_claim_quote_entailment,
    is_abstract_only_evidence,
    is_hypothesis_or_speculative_evidence,
    is_provisional_or_single_group_statement,
    is_review_or_editorial_source,
    is_secondary_citation_evidence,
    verify_quote_against_source,
)
from aristotle.store.repository import RepositoryBroker

_WIKI_FN_DEF_RE = re.compile(r"^\[\^((?:ev|clm)_[A-Za-z0-9_-]+)\]:")
_WIKI_FN_REF_RE = re.compile(r"\[\^((?:ev|clm)_[A-Za-z0-9_-]+)\](?!:)")
_WIKI_BARE_SOURCE_RE = re.compile(
    r"\b(?:pmid:\s*(\d+)|PMID[:\s]+(\d+)|doi:\s*(10\.\d{4,9}/[^\s,;)\]`]+))\b",
    re.IGNORECASE,
)


def _templates_dir() -> Path:
    return Path(__file__).parent / "templates"


def init_workspace(
    target_dir: Path,
    aims_source: Path | None = None,
    project_name: str | None = None,
) -> WorkspaceConfig:
    """Create a self-contained Aristotle project workspace in `target_dir`."""
    root = target_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    pname = project_name or root.name

    ws_tpl = _templates_dir() / "workspace"

    cfg_dest = root / "aristotle.toml"
    if not cfg_dest.exists():
        tpl_txt = (ws_tpl / "aristotle.toml").read_text(encoding="utf-8")
        cfg_dest.write_text(tpl_txt.replace("{project_name}", pname), encoding="utf-8")

    aims_dest = root / "aims.md"
    if aims_source is not None:
        shutil.copy2(aims_source.resolve(), aims_dest)
    elif not aims_dest.exists():
        tpl_aims = (ws_tpl / "aims.md").read_text(encoding="utf-8")
        aims_dest.write_text(tpl_aims.replace("{project_name}", pname), encoding="utf-8")

    errors_dest = root / "errors.md"
    if not errors_dest.exists():
        shutil.copy2(ws_tpl / "errors.md", errors_dest)

    wiki_conv_dest = root / "WIKI.md"
    if not wiki_conv_dest.exists():
        shutil.copy2(ws_tpl / "WIKI.md", wiki_conv_dest)

    gitignore_dest = root / ".gitignore"
    if not gitignore_dest.exists():
        shutil.copy2(ws_tpl / "gitignore_template", gitignore_dest)

    cfg = load_workspace_config(root)
    for d in (
        cfg.raw_aims_dir,
        cfg.raw_runs_dir,
        cfg.raw_compare_dir,
        cfg.wiki_dir / "aims",
        cfg.wiki_dir / "entities",
        cfg.artifacts_dir,
        cfg.state_dir,
    ):
        d.mkdir(parents=True, exist_ok=True)

    nodes, node_map = load_aims_file(cfg.aims_path, write_missing_ids=True)
    ensure_aim_folder_tree(cfg.raw_aims_dir, nodes, node_map)

    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    broker.initialize()
    broker.record_aim_tree(nodes)
    broker.export_state_jsonl()
    return cfg


def install_skill(
    install_antigravity: bool = True,
    install_claude: bool = True,
    local_project_dir: Path | None = None,
    home_dir: Path | None = None,
) -> list[Path]:
    """Install Aristotle's portable `SKILL.md` globally (for Antigravity & Claude Code) or into a project's `.agents/skills/`."""
    src_skill = _templates_dir() / "skill" / "SKILL.md"
    base_home = (home_dir or Path.home()).resolve()
    installed: list[Path] = []

    if install_antigravity:
        dest_agy = base_home / ".gemini" / "config" / "skills" / "aristotle" / "SKILL.md"
        dest_agy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_skill, dest_agy)
        installed.append(dest_agy)

    if install_claude:
        dest_claude = base_home / ".claude" / "skills" / "aristotle" / "SKILL.md"
        dest_claude.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_skill, dest_claude)
        installed.append(dest_claude)

    if local_project_dir is not None:
        dest_local = local_project_dir.resolve() / ".agents" / "skills" / "aristotle" / "SKILL.md"
        dest_local.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_skill, dest_local)
        installed.append(dest_local)

    return installed


def _extract_bare_source_id(m: re.Match[str]) -> str:
    if m.group(1):
        return f"pmid:{m.group(1)}"
    if m.group(2):
        return f"pmid:{m.group(2)}"
    return f"doi:{m.group(3).rstrip('.,;:')}"


def _audit_wiki_citations(
    cfg: WorkspaceConfig,
    active_ev_map: dict[str, dict[str, Any]],
    active_claim_sources: dict[str, set[str]],
) -> tuple[list[str], list[str]]:
    """Audit all scientific markdown pages in `wiki/` for WIKI.md §1 compliance (no bare PMIDs, no dangling footnotes)."""
    bare_citations: list[str] = []
    dangling_footnotes: list[str] = []
    if not cfg.wiki_dir.is_dir():
        return bare_citations, dangling_footnotes

    skip_names = {"index.md", "artifacts-review.md"}
    for md_path in sorted(cfg.wiki_dir.rglob("*.md")):
        if not md_path.is_file():
            continue
        if md_path.name in skip_names or ".review-" in md_path.name:
            continue

        rel = str(md_path.relative_to(cfg.root))
        raw_lines = md_path.read_text(encoding="utf-8").splitlines()
        defined_fns: set[str] = set()
        referenced_fns: list[str] = []

        in_frontmatter = bool(raw_lines and raw_lines[0].strip() == "---")
        in_code_fence = False
        in_feedback_callout = False

        for idx, line in enumerate(raw_lines, start=1):
            stripped = line.strip()
            if in_frontmatter:
                if idx > 1 and stripped == "---":
                    in_frontmatter = False
                continue
            if stripped.startswith("```"):
                in_code_fence = not in_code_fence
                continue
            if in_code_fence:
                continue

            m_def = _WIKI_FN_DEF_RE.match(stripped)
            if m_def:
                defined_fns.add(m_def.group(1))
                in_feedback_callout = False
                continue

            if stripped.lower().startswith("> [!feedback]"):
                in_feedback_callout = True
                continue
            if in_feedback_callout:
                if stripped.startswith(">"):
                    continue
                in_feedback_callout = False

            if not stripped or stripped.startswith("#"):
                continue

            referenced_fns.extend(_WIKI_FN_REF_RE.findall(line))

            # Check bare PMID/DOI citations per sentence (keeping trailing ` [^ev_...]` attached to its sentence)
            units = [line] if stripped.startswith("|") else re.split(r"(?<=[.!?])\s+(?!\[\^)", line)
            for unit in units:
                if not unit.strip():
                    continue
                unit_matches = list(_WIKI_BARE_SOURCE_RE.finditer(unit))
                if not unit_matches:
                    continue
                unit_fns = _WIKI_FN_REF_RE.findall(unit)
                unit_fn_sources: set[str] = set()
                for fid in unit_fns:
                    if fid in active_ev_map:
                        unit_fn_sources.add(str(active_ev_map[fid]["source_id"]).lower())
                    elif fid in active_claim_sources:
                        unit_fn_sources.update(active_claim_sources[fid])
                for m in unit_matches:
                    sid = _extract_bare_source_id(m).lower()
                    if not unit_fns or sid not in unit_fn_sources:
                        bare_citations.append(
                            f"{rel}:L{idx}: bare `{m.group(0)}` without matching [^ev_...] footnote"
                        )

        for fid in dict.fromkeys(referenced_fns):
            if fid not in defined_fns:
                dangling_footnotes.append(f"{rel}: [^{fid}] referenced without footnote definition")
            elif fid not in active_ev_map and fid not in active_claim_sources:
                dangling_footnotes.append(f"{rel}: [^{fid}] not found among active claims in kb.duckdb")

    return bare_citations, dangling_footnotes


def lint_workspace(cfg: WorkspaceConfig, broker: RepositoryBroker) -> dict[str, Any]:
    """Verify citation integrity, evidence-tier contracts, claim-quote entailment, and wiki footnote rules."""
    nodes, node_map = load_aims_file(cfg.aims_path, write_missing_ids=False)
    sources_map = broker.get_sources_map()
    active_ev_map = broker.get_all_active_evidence_map()

    missing_folders: list[str] = []
    folder_paths: dict[str, Path] = {}
    for n in nodes:
        folder = cfg.raw_aims_dir.joinpath(*n.rel_folder_parts(node_map))
        folder_paths[n.aim_id] = folder
        if not (folder / f"{n.slug}_summary.md").is_file():
            missing_folders.append(n.aim_id)
    orphaned_dirs = [
        str(p.relative_to(cfg.raw_aims_dir))
        for p in find_orphaned_aim_dirs(cfg.raw_aims_dir, folder_paths)
    ]

    retracted_claims: list[str] = []
    broken_quotes: list[str] = []
    tier_contract_violations: list[str] = []
    secondary_citation_warnings: list[str] = []
    claim_quote_entailment_warnings: list[str] = []
    active_claim_sources: dict[str, set[str]] = {}
    checked_claims = 0

    for n in nodes:
        for clm in broker.get_claims_for_aim(n.aim_id):
            checked_claims += 1
            active_claim_sources[clm.claim_id] = {ev.source_id.lower() for ev in clm.evidence}

            claim_all_abs = bool(clm.evidence)
            claim_is_curated_db = False
            for ev in clm.evidence:
                s_dict = sources_map.get(ev.source_id)
                if not s_dict:
                    broken_quotes.append(f"{clm.claim_id}: missing source {ev.source_id}")
                    continue
                if s_dict["is_retracted"]:
                    retracted_claims.append(f"{clm.claim_id} cites retracted {ev.source_id}")

                kind_val = str(s_dict.get("kind") or SourceKind.PRIMARY_PAPER.value)
                try:
                    kind_enum = SourceKind(kind_val)
                except ValueError:
                    kind_enum = SourceKind.PRIMARY_PAPER

                if kind_enum in (SourceKind.UNIPROT, SourceKind.PDB, SourceKind.NCBI_RECORD):
                    claim_is_curated_db = True

                temp_src = SourceRecord(
                    source_id=str(s_dict["source_id"]),
                    work_group_id=f"work:{s_dict['source_id']}",
                    kind=kind_enum,
                    title=str(s_dict["title"] or ""),
                    abstract=str(s_dict["abstract"] or ""),
                    full_text=str(s_dict["full_text"] or ""),
                    venue=str(s_dict.get("venue") or ""),
                    is_peer_reviewed=bool(s_dict.get("is_peer_reviewed", True)),
                    is_retracted=bool(s_dict["is_retracted"]),
                    raw_metadata=dict(s_dict.get("raw_metadata") or {}),
                )
                ok, _ = verify_quote_against_source(
                    ev.quote,
                    temp_src,
                    threshold=cfg.discovery.quote_match_threshold,
                )
                if not ok:
                    broken_quotes.append(f"{clm.claim_id}: quote mismatch against {ev.source_id}")

                ent_ok, ent_issues = check_claim_quote_entailment(clm.statement, ev.quote)
                if not ent_ok:
                    claim_quote_entailment_warnings.append(
                        f"{ev.evidence_id} ({clm.claim_id}): {'; '.join(ent_issues[:4])}"
                    )

                is_abs = is_abstract_only_evidence(temp_src, ev.locator)
                if not is_abs:
                    claim_all_abs = False

                is_rev = is_review_or_editorial_source(temp_src)
                is_sec, sec_reason = is_secondary_citation_evidence(ev.quote, ev.locator, clm.statement)
                is_hyp, hyp_reason = is_hypothesis_or_speculative_evidence(ev.quote, ev.locator, clm.statement)

                if is_sec and not is_rev:
                    secondary_citation_warnings.append(
                        f"{ev.evidence_id} ({clm.claim_id}, {ev.source_id}): {sec_reason}"
                    )

                if clm.evidence_tier in (EvidenceTier.TIER_1, EvidenceTier.TIER_2A):
                    if is_rev:
                        tier_contract_violations.append(
                            f"{clm.claim_id} ({ev.source_id}): review/editorial source tagged {clm.evidence_tier.value} (must be Tier_3)"
                        )
                    elif is_sec:
                        tier_contract_violations.append(
                            f"{clm.claim_id} ({ev.source_id}): secondary citation tagged {clm.evidence_tier.value} (must be Tier_3)"
                        )
                    elif is_hyp:
                        tier_contract_violations.append(
                            f"{clm.claim_id} ({ev.source_id}): {hyp_reason} tagged {clm.evidence_tier.value} (must be Tier_3)"
                        )

            if clm.evidence_tier == EvidenceTier.TIER_1 and not claim_is_curated_db:
                if clm.independent_replications < 1 or len({ev.source_id for ev in clm.evidence}) < 2:
                    tier_contract_violations.append(
                        f"{clm.claim_id}: single-source claim tagged Tier_1 without verified claim-level independent replication"
                    )
                if claim_all_abs:
                    tier_contract_violations.append(
                        f"{clm.claim_id}: abstract-only claim tagged Tier_1"
                    )
                if is_provisional_or_single_group_statement(clm.statement):
                    tier_contract_violations.append(
                        f"{clm.claim_id}: self-declared single-group/provisional claim tagged Tier_1"
                    )

    wiki_bare_source_citations, wiki_dangling_footnotes = _audit_wiki_citations(
        cfg,
        active_ev_map=active_ev_map,
        active_claim_sources=active_claim_sources,
    )

    return {
        "aims_count": len(nodes),
        "checked_claims": checked_claims,
        "missing_aim_summaries": missing_folders,
        "orphaned_aim_dirs": orphaned_dirs,
        "retracted_claim_warnings": retracted_claims,
        "broken_quotes": broken_quotes,
        "tier_contract_violations": tier_contract_violations,
        "secondary_citation_warnings": secondary_citation_warnings,
        "claim_quote_entailment_warnings": claim_quote_entailment_warnings,
        "wiki_bare_source_citations": wiki_bare_source_citations,
        "wiki_dangling_footnotes": wiki_dangling_footnotes,
        "clean": not (
            missing_folders
            or orphaned_dirs
            or retracted_claims
            or broken_quotes
            or tier_contract_violations
            or secondary_citation_warnings
            or claim_quote_entailment_warnings
            or wiki_bare_source_citations
            or wiki_dangling_footnotes
        ),
    }
