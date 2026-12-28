"""Typer CLI entry point for Aristotle (`aristotle`)."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from aristotle.agents.coordinator import Coordinator
from aristotle.agents.internal_critic import InternalCritic, promote_to_errors_ledger
from aristotle.aims import load_aims_file
from aristotle.artifacts.store import ArtifactStore
from aristotle.config import load_workspace_config
from aristotle.connectors.base import OPENALEX_MAILTO_WARNING, is_openalex_mailto_configured
from aristotle.connectors.local_mcp import import_local_file
from aristotle.domain.models import EvidenceTier, FeedbackRecord
from aristotle.store.repository import RepositoryBroker
from aristotle.wiki.compiler import WikiCompiler, collect_workspace_feedback, compare_perspectives
from aristotle.workspace import init_workspace, install_skill, lint_workspace

app = typer.Typer(
    name="aristotle",
    help="Aristotle: Multi-project AI co-scientist with recursive Aim sub-agents, DuckDB provenance, and Internal_critic QC.",
    no_args_is_help=True,
)
feedback_app = typer.Typer(help="Record and harvest researcher feedback.")
artifact_app = typer.Typer(help="Manage local curated artifacts in DuckDB.")
critique_app = typer.Typer(help="Run Internal_critic cross-model-family KB QC and promote findings to errors.md.")

app.add_typer(feedback_app, name="feedback")
app.add_typer(artifact_app, name="artifact")
app.add_typer(critique_app, name="critique")

console = Console()


@app.command("init")
def cmd_init(
    directory: Path = typer.Argument(..., help="Target project workspace directory to initialize."),
    aims: Path | None = typer.Option(None, "--aims", help="Optional existing aims.md file to copy in."),
    name: str | None = typer.Option(None, "--name", help="Human-readable project name."),
) -> None:
    """Initialize a self-contained Aristotle workspace in any project folder."""
    cfg = init_workspace(directory, aims_source=aims, project_name=name)
    console.print(f"[bold green]Initialized Aristotle workspace:[/bold green] {cfg.root}")
    console.print(f"  • Aims spec:     {cfg.aims_path}")
    console.print(f"  • Error ledger:  {cfg.errors_path}")
    console.print(f"  • Recursive raw: {cfg.raw_aims_dir}")
    console.print(f"  • Living wiki:   {cfg.wiki_dir}")
    console.print(f"  • DuckDB store:  {cfg.db_path}")


@app.command("install-skill")
def cmd_install_skill(
    antigravity: bool = typer.Option(True, "--antigravity/--no-antigravity", help="Install into ~/.gemini/config/skills/aristotle/"),
    claude: bool = typer.Option(True, "--claude/--no-claude", help="Install into ~/.claude/skills/aristotle/"),
    local_dir: Path | None = typer.Option(None, "--local-dir", help="Also install into <dir>/.agents/skills/aristotle/"),
) -> None:
    """Install Aristotle's portable SKILL.md so Antigravity and Claude Code can use it across projects."""
    paths = install_skill(
        install_antigravity=antigravity,
        install_claude=claude,
        local_project_dir=local_dir,
    )
    for p in paths:
        console.print(f"[green]Installed skill:[/green] {p}")


@app.command("status")
def cmd_status(
    workspace: Path | None = typer.Option(None, "--workspace", "-w", help="Workspace directory (auto-detected from CWD if omitted)."),
) -> None:
    """Display Research Aims hierarchy, verified claim tiers, pending feedback, and artifacts."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    broker.initialize()
    nodes, _ = load_aims_file(cfg.aims_path, write_missing_ids=False)

    table = Table(title=f"Aristotle Workspace — {cfg.project_name} ({cfg.root})")
    table.add_column("Aim ID", style="cyan", no_wrap=True)
    table.add_column("Title")
    table.add_column("Tier 1 (Indep.)", justify="right", style="green")
    table.add_column("Tier 2A/2B", justify="right", style="yellow")
    table.add_column("Tier 3 / Contested", justify="right", style="magenta")

    for n in nodes:
        indent = "  " * max(0, n.level - 2)
        claims = broker.get_claims_for_aim(n.aim_id)
        t1 = sum(1 for c in claims if c.evidence_tier == EvidenceTier.TIER_1)
        t2 = sum(1 for c in claims if c.evidence_tier in (EvidenceTier.TIER_2A, EvidenceTier.TIER_2B))
        t3 = sum(1 for c in claims if c.evidence_tier in (EvidenceTier.TIER_3, EvidenceTier.CONTESTED))
        table.add_row(n.aim_id, f"{indent}{n.title}", str(t1), str(t2), str(t3))

    console.print(table)
    unconsumed = broker.get_unconsumed_feedback()
    proposed_arts = broker.list_artifacts(status="proposed")
    console.print(
        f"Unconsumed feedback items: [bold]{len(unconsumed)}[/bold] · "
        f"Proposed artifacts awaiting review: [bold]{len(proposed_arts)}[/bold]"
    )


@app.command("run")
def cmd_run(
    aim: str | None = typer.Option(None, "--aim", "-a", help="Scope run to a specific Aim or Sub-Aim (e.g. A1.1)."),
    profile: str | None = typer.Option(None, "--profile", "-p", help="Model profile in aristotle.toml (e.g. default, openai, gemini, local, mock)."),
    model: str | None = typer.Option(None, "--model", "-m", help="Runtime provider/model override for all discovery roles."),
    effort: str | None = typer.Option(None, "--effort", help="Optional reasoning effort override: none|low|medium|high."),
    perspective: str | None = typer.Option(None, "--perspective", help="Label for this LLM perspective."),
    compile_wiki: bool = typer.Option(True, "--compile/--no-compile", help="Compile wiki/ after roll-up."),
    with_internal_critic: bool = typer.Option(
        False,
        "--with-internal-critic",
        "--with-diogenes",
        help="Automatically run Aristotle's Internal_critic QC on compiled Aim pages.",
    ),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Run independent Aim sub-agents, verify quotes & replication quality, roll up parent Aims, and update wiki."""
    cfg = load_workspace_config(workspace)
    prof = cfg.get_profile(profile)
    primary_model = prof.model_for_role("extractor", override=model)
    if (
        not primary_model.startswith("mock")
        and "openalex" in cfg.discovery.connectors
        and not is_openalex_mailto_configured()
    ):
        console.print(f"[bold yellow]Warning:[/bold yellow] {OPENALEX_MAILTO_WARNING}")
    coord = Coordinator(cfg)
    result = asyncio.run(
        coord.run(
            scope_aim_id=aim,
            profile_name=profile,
            model_override=model,
            effort=effort,
            perspective=perspective,
            compile_wiki=compile_wiki,
            with_internal_critic=with_internal_critic,
        )
    )
    console.print(f"[bold green]Completed run `{result['run_id']}`[/bold green]")
    console.print(f"  • Leaf sub-aims executed: {result['leaf_aims']}")
    console.print(f"  • Parent aims rolled up:  {result['rolled_up_aims']}")
    console.print(f"  • Sources processed:      {result['sources_processed']}")
    console.print(f"  • Verified claims stored: {result['verified_claims']}")
    orph = result.get("orphaned_aim_dirs") or {}
    if orph.get("pruned") or orph.get("archived"):
        console.print(
            f"  • Orphaned Aim dirs:      pruned={orph.get('pruned', [])}, archived={orph.get('archived', [])}"
        )
    if result["internal_critic_reviews"]:
        console.print(f"  • Internal_critic QC:     {result['internal_critic_reviews']}")


@app.command("rollup")
def cmd_rollup(
    aim: str | None = typer.Option(None, "--aim", "-a"),
    profile: str | None = typer.Option(None, "--profile", "-p"),
    model: str | None = typer.Option(None, "--model", "-m"),
    effort: str | None = typer.Option(None, "--effort", help="Optional reasoning effort override: none|low|medium|high."),
    perspective: str | None = typer.Option(None, "--perspective"),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Re-run bottom-up parent Aim summary synthesis from child Sub-Aim summaries."""
    cfg = load_workspace_config(workspace)
    coord = Coordinator(cfg)
    paths = asyncio.run(
        coord.rollup_only(
            scope_aim_id=aim,
            profile_name=profile,
            model_override=model,
            effort=effort,
            perspective=perspective,
        )
    )
    for p in paths:
        console.print(f"[green]Rolled up:[/green] {p}")


@app.command("compile")
def cmd_compile(
    aim: str | None = typer.Option(None, "--aim", "-a"),
    profile: str | None = typer.Option(None, "--profile", "-p"),
    model: str | None = typer.Option(None, "--model", "-m"),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Compile researcher-editable `/wiki` pages from `/raw/aims/` + feedback while protecting human edits."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    compiler = WikiCompiler(cfg, broker)
    pages = asyncio.run(
        compiler.compile_workspace(scope_aim_id=aim, profile_name=profile, model_override=model)
    )
    for p in pages:
        console.print(f"[green]Compiled:[/green] {p.relative_to(cfg.root)}")


@critique_app.command("run")
def cmd_critique_run(
    target: str = typer.Argument(..., help="Artifact path (e.g. wiki/aims/A1.md) or Aim ID (e.g. A1, A1.1)."),
    profile: str | None = typer.Option(None, "--profile", "-p"),
    model: str | None = typer.Option(None, "--model", "-m", help="Critic model (must be disjoint family from author unless --allow-same-family)."),
    effort: str | None = typer.Option(None, "--effort", help="Reasoning effort: low|medium|high."),
    allow_same_family: bool = typer.Option(False, "--allow-same-family", help="Override the disjoint model-family rule."),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Run Internal_critic epistemic QC against an Aim summary, wiki page, or `aims.md`."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    target_path = _resolve_critique_target(target, cfg)

    critic = InternalCritic(cfg, broker)
    rec = asyncio.run(
        critic.critique(
            target_path=target_path,
            profile_name=profile,
            requested_model=model,
            effort=effort,
            allow_same_family=allow_same_family,
        )
    )
    console.print(
        f"[bold cyan]Internal_critic verdict:[/bold cyan] {rec.verdict} "
        f"(critic=`{rec.critic_model}`, review=`{rec.review_path}`)"
    )


@critique_app.command("promote")
def cmd_critique_promote(
    review_file: Path = typer.Argument(..., help="Path to the Internal_critic `.review-<model>.md` sidecar file."),
    note: str = typer.Option(..., "--note", "-n", help="Concise standing error/bias description to append to errors.md."),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Promote a researcher-confirmed Internal_critic objection into `<workspace>/errors.md`."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    rpath = review_file if review_file.is_absolute() else (cfg.root / review_file)
    ledger = promote_to_errors_ledger(cfg, broker, rpath, note)
    console.print(f"[green]Promoted standing error into:[/green] {ledger}")


def _resolve_critique_target(target: str, cfg) -> Path:
    cand = Path(target)
    if cand.is_file():
        return cand.resolve()
    ws_cand = cfg.root / target
    if ws_cand.is_file():
        return ws_cand.resolve()
    # Check if `target` is an Aim ID (e.g. A1 or A1.1)
    wiki_cand = cfg.wiki_dir / "aims" / f"{target}.md"
    if wiki_cand.is_file():
        return wiki_cand.resolve()
    nodes, node_map = load_aims_file(cfg.aims_path, write_missing_ids=False)
    if target in node_map:
        node = node_map[target]
        raw_sum = cfg.raw_aims_dir.joinpath(*node.rel_folder_parts(node_map)) / f"{node.slug}_summary.md"
        if raw_sum.is_file():
            return raw_sum.resolve()
    raise FileNotFoundError(f"Could not resolve target '{target}' to a file or Aim ID in {cfg.root}")


@feedback_app.command("add")
def cmd_feedback_add(
    text: str = typer.Argument(..., help="Feedback instruction or factual correction."),
    aim: str | None = typer.Option(None, "--aim", "-a"),
    intent: str = typer.Option("scope_shift", "--intent"),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Record explicit researcher feedback for the next discovery or synthesis iteration."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    fb = FeedbackRecord(
        feedback_id=f"fb_{uuid.uuid4().hex[:10]}",
        aim_id=aim,
        target_kind="aim" if aim else "project",
        target_id=aim,
        intent=intent,
        raw_text=text,
        origin="cli",
    )
    broker.record_feedback(fb)
    console.print(f"[green]Recorded feedback `{fb.feedback_id}`[/green] (aim={aim or 'all'})")


@feedback_app.command("collect")
def cmd_feedback_collect(
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Harvest `> [!feedback]` callouts, human wiki edits, and artifact checkboxes."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    items = collect_workspace_feedback(cfg, broker)
    console.print(f"[green]Collected {len(items)} new feedback/edit item(s).[/green]")


@artifact_app.command("list")
def cmd_artifact_list(
    status: str | None = typer.Option(None, "--status", help="Filter by proposed | kept | dropped."),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """List artifacts tracked in `kb.duckdb`."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    rows = broker.list_artifacts(status=status)
    table = Table(title="Workspace Artifacts")
    table.add_column("ID (prefix)", style="cyan")
    table.add_column("Kind")
    table.add_column("Status")
    table.add_column("Filename")
    table.add_column("Reason")
    for r in rows:
        table.add_row(str(r["artifact_id"])[:12], str(r["kind"]), str(r["curation_status"]), str(r["filename"]), str(r["reason"] or ""))
    console.print(table)


@artifact_app.command("keep")
def cmd_artifact_keep(
    artifact_id: str = typer.Argument(..., help="Artifact SHA-256 ID or prefix."),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Mark a proposed artifact as `kept`."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    n = broker.update_artifact_status(artifact_id, "kept")
    console.print(f"[green]Marked {n} artifact(s) as kept.[/green]")


@artifact_app.command("drop")
def cmd_artifact_drop(
    artifact_id: str = typer.Argument(..., help="Artifact SHA-256 ID or prefix."),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Mark a proposed artifact as `dropped`."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    n = broker.update_artifact_status(artifact_id, "dropped")
    console.print(f"[yellow]Marked {n} artifact(s) as dropped.[/yellow]")


@artifact_app.command("add")
def cmd_artifact_add(
    file_path: Path = typer.Argument(..., help="Local PDF, FASTA, PDB/mmCIF, or table file to import."),
    aim: list[str] | None = typer.Option(
        None,
        "--aim",
        "-a",
        help="Aim ID(s) to tag (repeatable or comma-separated, e.g. --aim A1.3 --aim A4.1).",
    ),
    note: str = typer.Option("", "--note", "-n"),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Import a local file (PDF, FASTA, PDB, table) into the content-addressed store and DuckDB."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    store = ArtifactStore(cfg.artifacts_dir, cfg.shared_cache_dir)
    art, src, seqs, structs = import_local_file(file_path.resolve(), store, aim_ids=aim, note=note)
    with broker._writer_conn() as conn:
        broker._upsert_source(conn, src)
    broker.record_artifact(art, sequences=seqs, structures=structs)
    console.print(
        f"[green]Imported `{art.filename}`[/green] → `{art.artifact_id[:12]}` "
        f"(aims={art.aim_ids}, full_text_chars={len(src.full_text)}, "
        f"sequences={len(seqs)}, structures={len(structs)})"
    )


@app.command("compare")
def cmd_compare(
    aim: str = typer.Option(..., "--aim", "-a", help="Aim ID to compare."),
    perspectives: str = typer.Option(..., "--perspectives", help="Comma-separated pair, e.g. gemini,claude"),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Compare verified claims across two LLM perspectives on the same Aim."""
    parts = [p.strip() for p in perspectives.split(",") if p.strip()]
    if len(parts) != 2:
        raise typer.BadParameter("Provide exactly two comma-separated perspective labels, e.g. `gemini,claude`.")
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    out = compare_perspectives(cfg, broker, aim, parts[0], parts[1])
    console.print(f"[green]Wrote comparison report:[/green] {out.relative_to(cfg.root)}")


@app.command("sql")
def cmd_sql(
    query: str = typer.Argument(..., help="Read-only SQL SELECT query against kb.duckdb."),
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Run a read-only SQL query against `kb.duckdb`."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    cols, rows = broker.query_readonly(query)
    table = Table()
    for c in cols:
        table.add_column(str(c))
    for r in rows:
        table.add_row(*(str(v) for v in r))
    console.print(table)


@app.command("lint")
def cmd_lint(
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Check citation quote grounding, retracted papers, and recursive folder integrity."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    report = lint_workspace(cfg, broker)
    if report["clean"]:
        console.print(
            f"[bold green]Workspace clean:[/bold green] {report['checked_claims']} active claim(s) verified across {report['aims_count']} aim(s)."
        )
    else:
        console.print(f"[bold red]Lint issues detected:[/bold red] {report}")
        raise typer.Exit(code=1)


@app.command("rebuild")
def cmd_rebuild(
    workspace: Path | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """ deterministically reconstruct `kb.duckdb` from git-tracked `state/*.jsonl` exports."""
    cfg = load_workspace_config(workspace)
    broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
    counts = broker.rebuild_from_state()
    console.print(f"[bold green]Rebuilt {cfg.db_path} from state/*.jsonl:[/bold green] {counts}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
