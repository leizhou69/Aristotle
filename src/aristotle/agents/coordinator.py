"""Coordinator: Orchestrates `aims.md` diffing, concurrent leaf `AimSubAgent` runs, single-writer DuckDB commits, bottom-up `RollUpAgent`, Wiki compilation, and optional Internal_critic QC."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
import warnings
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from aristotle.agents.internal_critic import InternalCritic
from aristotle.agents.rollup import RollUpAgent
from aristotle.agents.subagent import AimSubAgent
from aristotle.aims import (
    diff_aim_trees,
    ensure_aim_folder_tree,
    load_aims_file,
    postorder_aim_ids,
    prune_orphaned_aim_dirs,
)
from aristotle.artifacts.store import ArtifactStore
from aristotle.config import WorkspaceConfig
from aristotle.connectors import (
    OPENALEX_MAILTO_WARNING,
    ConnectorResult,
    EuropePMCConnector,
    ICiteConnector,
    OpenAlexConnector,
    PubMedConnector,
    SourceConnector,
    build_connector_map,
    is_openalex_mailto_configured,
)
from aristotle.domain.models import RunRecord
from aristotle.models.gateway import ModelGateway, create_gateway
from aristotle.store.repository import RepositoryBroker
from aristotle.wiki.compiler import WikiCompiler, collect_workspace_feedback

logger = logging.getLogger(__name__)


class _OfflineNoOpConnector:
    def __init__(self, name: str) -> None:
        self.name = name

    async def search(self, query: str, max_results: int = 10) -> ConnectorResult:
        return ConnectorResult()


class Coordinator:
    """Owns the multi-agent discovery & roll-up lifecycle for an Aristotle workspace."""

    def __init__(
        self,
        cfg: WorkspaceConfig,
        broker: RepositoryBroker | None = None,
        gateway: ModelGateway | None = None,
        connectors: dict[str, SourceConnector] | None = None,
    ) -> None:
        self.cfg = cfg
        self.broker = broker or RepositoryBroker(cfg.db_path, cfg.state_dir)
        self.artifact_store = ArtifactStore(cfg.artifacts_dir, cfg.shared_cache_dir)
        self._gateway = gateway
        self._connectors = connectors

    async def run(
        self,
        scope_aim_id: str | None = None,
        profile_name: str | None = None,
        model_override: str | None = None,
        effort: str | None = None,
        perspective: str | None = None,
        compile_wiki: bool = True,
        with_internal_critic: bool = False,
        with_diogenes: bool = False,
    ) -> dict[str, Any]:
        self.broker.initialize()
        collect_workspace_feedback(self.cfg, self.broker)

        nodes, node_map = load_aims_file(self.cfg.aims_path, write_missing_ids=True)
        prev_map = self.broker.record_aim_tree(nodes)
        diffs = diff_aim_trees(prev_map, node_map)
        folder_paths = ensure_aim_folder_tree(self.cfg.raw_aims_dir, nodes, node_map)
        orphan_report = prune_orphaned_aim_dirs(self.cfg.raw_aims_dir, folder_paths)

        profile = self.cfg.get_profile(profile_name)
        eff = effort if effort is not None else profile.effort
        primary_model = profile.model_for_role("extractor", override=model_override)
        is_mock = primary_model.startswith("mock")
        persp = perspective or profile.name
        gw = self._gateway or create_gateway(primary_model)

        run_warnings: list[str] = []
        if not is_mock and "openalex" in self.cfg.discovery.connectors and not is_openalex_mailto_configured():
            run_warnings.append(OPENALEX_MAILTO_WARNING)
            logger.warning(OPENALEX_MAILTO_WARNING)
            warnings.warn(OPENALEX_MAILTO_WARNING, UserWarning, stacklevel=2)

        root_run_id = f"run_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        run_models = dict(profile.roles)
        if model_override:
            run_models["override"] = model_override
        if eff:
            run_models["effort"] = eff
        root_run = RunRecord(
            run_id=root_run_id,
            aim_id=scope_aim_id,
            run_kind="discovery",
            perspective=persp,
            models_used=run_models,
            status="running",
        )
        self.broker.upsert_run(root_run)

        leaf_ids, parent_rollup_ids = postorder_aim_ids(scope_aim_id, nodes, node_map)
        errors_text = self.cfg.errors_path.read_text(encoding="utf-8") if self.cfg.errors_path.exists() else ""

        sem = asyncio.Semaphore(self.cfg.max_concurrent_subagents)
        total_claims = 0
        total_sources = 0

        async with httpx.AsyncClient() as http_client:
            if self._connectors is not None:
                conn_map = self._connectors
            elif is_mock:
                # Offline-safe mock mode: never hit external APIs when `--profile mock` runs without injected connectors
                conn_map = {name: _OfflineNoOpConnector(name) for name in self.cfg.discovery.connectors}
            else:
                conn_map = build_connector_map(client=http_client)

            pm_conn = conn_map.get("pubmed")
            epmc_conn = conn_map.get("europepmc")
            oa_conn = conn_map.get("openalex")
            subagent = AimSubAgent(
                cfg=self.cfg,
                gateway=gw,
                connectors=conn_map,
                artifact_store=self.artifact_store,
                icite=ICiteConnector(client=http_client),
                openalex=oa_conn if isinstance(oa_conn, OpenAlexConnector) else OpenAlexConnector(client=http_client),
                pubmed=pm_conn if isinstance(pm_conn, PubMedConnector) else PubMedConnector(client=http_client),
                europepmc=(
                    epmc_conn
                    if isinstance(epmc_conn, EuropePMCConnector)
                    else EuropePMCConnector(client=http_client)
                ),
            )

            async def _run_leaf(aid: str) -> tuple[int, int]:
                async with sem:
                    node = node_map[aid]
                    parent = node_map.get(node.parent_id) if node.parent_id else None
                    fb_items = self.broker.get_unconsumed_feedback(aim_id=aid)
                    local_srcs = self.broker.get_kept_local_sources_for_aim(aid)
                    sub = await subagent.run_aim(
                        aim=node,
                        parent_aim=parent,
                        aim_folder=folder_paths[aid],
                        run_id=root_run_id,
                        profile=profile,
                        perspective=persp,
                        feedback_items=fb_items,
                        errors_ledger_text=errors_text,
                        model_override=model_override,
                        effort=eff,
                        local_sources=local_srcs,
                    )
                    await self.broker.submit_discovery(sub)
                    self.broker.mark_feedback_consumed([f.feedback_id for f in fb_items], root_run_id)
                    return len(sub.sources), len(sub.claims)

            leaf_results = await asyncio.gather(*(_run_leaf(aid) for aid in leaf_ids))
            for n_src, n_clm in leaf_results:
                total_sources += n_src
                total_claims += n_clm

        # Bottom-up roll-up across ancestor Aims
        rollup_agent = RollUpAgent(self.cfg, gw)
        rolled_up_paths: list[str] = []
        for pid in parent_rollup_ids:
            pnode = node_map[pid]
            children = [node_map[cid] for cid in pnode.children if cid in node_map]
            rpath = await rollup_agent.rollup_parent(
                parent=pnode,
                children=children,
                folder_paths=folder_paths,
                run_id=root_run_id,
                profile=profile,
                perspective=persp,
                errors_ledger_text=errors_text,
                model_override=model_override,
                effort=eff,
            )
            rolled_up_paths.append(str(rpath.relative_to(self.cfg.root)))

        # Write frozen run manifest under `raw/runs/<run_id>/manifest.json`
        run_dir = self.cfg.raw_runs_dir / root_run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "run_id": root_run_id,
            "perspective": persp,
            "profile": profile.name,
            "effort": eff,
            "scope_aim_id": scope_aim_id,
            "leaf_aims_executed": leaf_ids,
            "parent_aims_rolled_up": parent_rollup_ids,
            "aim_diffs": [d.model_dump() for d in diffs],
            "orphaned_aim_dirs": orphan_report,
            "warnings": run_warnings,
            "sources_processed": total_sources,
            "verified_claims_added": total_claims,
            "completed_at": datetime.now(UTC).isoformat(),
        }
        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        compiled_pages: list[Path] = []
        if compile_wiki:
            compiler = WikiCompiler(self.cfg, self.broker, gw)
            compiled_pages = await compiler.compile_workspace(
                scope_aim_id=scope_aim_id,
                profile_name=profile.name,
                model_override=model_override,
            )

        critique_reviews: list[str] = []
        if with_internal_critic or with_diogenes:
            critic = InternalCritic(self.cfg, self.broker, gateway=self._gateway)
            targets = [p for p in compiled_pages if p.parent.name == "aims"]
            if not targets and leaf_ids:
                lnode = node_map[leaf_ids[0]]
                targets = [folder_paths[lnode.aim_id] / f"{lnode.slug}_summary.md"]
            for tpath in targets:
                crec = await critic.critique(target_path=tpath, profile_name=profile.name)
                critique_reviews.append(crec.review_path)

        root_run.status = "completed"
        root_run.ended_at = datetime.now(UTC)
        root_run.metrics = {
            "leaf_aims": len(leaf_ids),
            "rolled_up_aims": len(parent_rollup_ids),
            "sources_processed": total_sources,
            "verified_claims": total_claims,
            "critiques": critique_reviews,
            "warnings": run_warnings,
            "orphaned_aim_dirs": orphan_report,
        }
        self.broker.upsert_run(root_run)

        return {
            "run_id": root_run_id,
            "leaf_aims": leaf_ids,
            "rolled_up_aims": parent_rollup_ids,
            "sources_processed": total_sources,
            "verified_claims": total_claims,
            "compiled_wiki_pages": [str(p.relative_to(self.cfg.root)) for p in compiled_pages],
            "internal_critic_reviews": critique_reviews,
            "diogenes_reviews": critique_reviews,
            "warnings": run_warnings,
            "orphaned_aim_dirs": orphan_report,
        }

    async def rollup_only(
        self,
        scope_aim_id: str | None = None,
        profile_name: str | None = None,
        model_override: str | None = None,
        effort: str | None = None,
        perspective: str | None = None,
    ) -> list[str]:
        nodes, node_map = load_aims_file(self.cfg.aims_path, write_missing_ids=False)
        folder_paths = ensure_aim_folder_tree(self.cfg.raw_aims_dir, nodes, node_map)
        _, parent_ids = postorder_aim_ids(scope_aim_id, nodes, node_map)
        profile = self.cfg.get_profile(profile_name)
        eff = effort if effort is not None else profile.effort
        writer_model = profile.model_for_role("rollup_writer", override=model_override)
        gw = self._gateway or create_gateway(writer_model)
        errors_text = self.cfg.errors_path.read_text(encoding="utf-8") if self.cfg.errors_path.exists() else ""
        run_id = f"run_rollup_{uuid.uuid4().hex[:8]}"
        rollup_agent = RollUpAgent(self.cfg, gw)

        out: list[str] = []
        for pid in parent_ids:
            pnode = node_map[pid]
            children = [node_map[cid] for cid in pnode.children if cid in node_map]
            rpath = await rollup_agent.rollup_parent(
                parent=pnode,
                children=children,
                folder_paths=folder_paths,
                run_id=run_id,
                profile=profile,
                perspective=perspective or profile.name,
                errors_ledger_text=errors_text,
                model_override=model_override,
                effort=eff,
            )
            out.append(str(rpath.relative_to(self.cfg.root)))
        return out
