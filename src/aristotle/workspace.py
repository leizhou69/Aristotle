"""Multi-project workspace initialization, global skill installer, and integrity linter."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from aristotle.aims import ensure_aim_folder_tree, find_orphaned_aim_dirs, load_aims_file
from aristotle.config import WorkspaceConfig, load_workspace_config
from aristotle.domain.models import SourceRecord
from aristotle.quality import verify_quote_against_source
from aristotle.store.repository import RepositoryBroker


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


def lint_workspace(cfg: WorkspaceConfig, broker: RepositoryBroker) -> dict[str, Any]:
    """Verify citation integrity, retracted sources, and Aim folder completeness."""
    nodes, node_map = load_aims_file(cfg.aims_path, write_missing_ids=False)
    sources_map = broker.get_sources_map()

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
    checked_claims = 0

    for n in nodes:
        for clm in broker.get_claims_for_aim(n.aim_id):
            checked_claims += 1
            for ev in clm.evidence:
                s_dict = sources_map.get(ev.source_id)
                if not s_dict:
                    broken_quotes.append(f"{clm.claim_id}: missing source {ev.source_id}")
                    continue
                if s_dict["is_retracted"]:
                    retracted_claims.append(f"{clm.claim_id} cites retracted {ev.source_id}")
                temp_src = SourceRecord(
                    source_id=str(s_dict["source_id"]),
                    work_group_id=f"work:{s_dict['source_id']}",
                    title=str(s_dict["title"] or ""),
                    abstract=str(s_dict["abstract"] or ""),
                    full_text=str(s_dict["full_text"] or ""),
                    is_retracted=bool(s_dict["is_retracted"]),
                )
                ok, _ = verify_quote_against_source(
                    ev.quote,
                    temp_src,
                    threshold=cfg.discovery.quote_match_threshold,
                )
                if not ok:
                    broken_quotes.append(f"{clm.claim_id}: quote mismatch against {ev.source_id}")

    return {
        "aims_count": len(nodes),
        "checked_claims": checked_claims,
        "missing_aim_summaries": missing_folders,
        "orphaned_aim_dirs": orphaned_dirs,
        "retracted_claim_warnings": retracted_claims,
        "broken_quotes": broken_quotes,
        "clean": not (missing_folders or orphaned_dirs or retracted_claims or broken_quotes),
    }
