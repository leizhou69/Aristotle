"""MCP Server (`aristotle-mcp`) exposing Aristotle operations to Antigravity, Claude Code, and MCP clients."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from aristotle.agents.coordinator import Coordinator
from aristotle.agents.internal_critic import InternalCritic
from aristotle.config import load_workspace_config
from aristotle.domain.models import FeedbackRecord
from aristotle.store.repository import RepositoryBroker
from aristotle.wiki.compiler import WikiCompiler
from aristotle.workspace import init_workspace, lint_workspace


def build_mcp_server() -> Any:
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "The `mcp` package is required to run `aristotle-mcp`. Install with `pip install 'aristotle-agent[mcp]'`."
        ) from exc

    mcp = FastMCP("aristotle")

    @mcp.tool()
    def aristotle_init(directory: str, project_name: str | None = None) -> dict[str, str]:
        """Initialize a new Aristotle research project workspace in `directory`."""
        cfg = init_workspace(Path(directory), project_name=project_name)
        return {"workspace": str(cfg.root), "aims_path": str(cfg.aims_path), "db_path": str(cfg.db_path)}

    @mcp.tool()
    async def aristotle_run_aim(
        workspace: str,
        aim_id: str | None = None,
        profile: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        perspective: str | None = None,
        with_internal_critic: bool = False,
    ) -> dict[str, Any]:
        """Run independent Aim sub-agent discovery, bottom-up roll-up, and wiki synthesis."""
        cfg = load_workspace_config(Path(workspace))
        coord = Coordinator(cfg)
        return await coord.run(
            scope_aim_id=aim_id,
            profile_name=profile,
            model_override=model,
            effort=effort,
            perspective=perspective,
            with_internal_critic=with_internal_critic,
        )

    @mcp.tool()
    async def aristotle_compile_wiki(
        workspace: str,
        aim_id: str | None = None,
        profile: str | None = None,
    ) -> list[str]:
        """Compile `/wiki` from `/raw/aims/` + feedback while protecting human edits."""
        cfg = load_workspace_config(Path(workspace))
        broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
        pages = await WikiCompiler(cfg, broker).compile_workspace(scope_aim_id=aim_id, profile_name=profile)
        return [str(p.relative_to(cfg.root)) for p in pages]

    @mcp.tool()
    async def aristotle_critique(
        workspace: str,
        target_path: str,
        model: str | None = None,
        effort: str = "high",
    ) -> dict[str, Any]:
        """Run Internal_critic cross-model-family KB QC on a summary, wiki page, or aims.md."""
        cfg = load_workspace_config(Path(workspace))
        broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
        tpath = Path(target_path) if Path(target_path).is_absolute() else (cfg.root / target_path)
        rec = await InternalCritic(cfg, broker).critique(
            target_path=tpath,
            requested_model=model,
            effort=effort,
        )
        return rec.model_dump(mode="json")

    @mcp.tool()
    def aristotle_record_feedback(
        workspace: str,
        text: str,
        aim_id: str | None = None,
        intent: str = "scope_shift",
    ) -> str:
        """Record researcher feedback for an Aim or the whole workspace."""
        import uuid

        cfg = load_workspace_config(Path(workspace))
        broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
        fb = FeedbackRecord(
            feedback_id=f"fb_{uuid.uuid4().hex[:10]}",
            aim_id=aim_id,
            raw_text=text,
            intent=intent,
            origin="mcp",
        )
        broker.record_feedback(fb)
        return fb.feedback_id

    @mcp.tool()
    def aristotle_query_sql(workspace: str, sql: str) -> str:
        """Execute a read-only SQL SELECT query against the project's `kb.duckdb`."""
        cfg = load_workspace_config(Path(workspace))
        broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
        cols, rows = broker.query_readonly(sql)
        return json.dumps([dict(zip(cols, r)) for r in rows], default=str, indent=2)

    @mcp.tool()
    def aristotle_lint(workspace: str) -> dict[str, Any]:
        """Check citation quote grounding, retractions, and folder completeness."""
        cfg = load_workspace_config(Path(workspace))
        broker = RepositoryBroker(cfg.db_path, cfg.state_dir)
        return lint_workspace(cfg, broker)

    return mcp


def main() -> None:
    server = build_mcp_server()
    server.run()


if __name__ == "__main__":
    main()
