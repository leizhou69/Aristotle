# Aristotle

**Aristotle** is an AI-native, multi-project scientific co-scientist. Given a hierarchical `aims.md` specification inside *any* project folder, Aristotle dispatches independent sub-agents per Aim/Sub-Aim, discovers primary evidence across biomedical literature and biological databases (**PubMed**, **NCBI Gene/Protein/Nucleotide**, **Europe PMC**, **OpenAlex**, **NIH iCite**, **UniProt**, **RCSB PDB**), verifies quotes mechanically, scores claims by citation velocity and **independent-group replication**, curates artifacts in a local **DuckDB** (`kb.duckdb`), compiles a Karpathy-style `/raw` → `/wiki` knowledge base, and audits syntheses with **Diogenes** (an independent, cross-model-family epistemic critic).

See [DESIGN.md](./DESIGN.md) for the full architecture specification.

## Quickstart Across Multiple Projects

### 1. Install Once
```bash
uv venv .venv
source .venv/bin/activate
uv pip install -e ".[llm,pdf,mcp,dev]"

# Optional: install global SKILL.md for Antigravity & Claude Code
aristotle install-skill
```

### 2. Initialize Any Research Project Workspace
```bash
aristotle init ~/Projects/Serpin-RCL
cd ~/Projects/Serpin-RCL

# Edit aims.md with your Research Aims & Sub-Aims, then run discovery:
aristotle run --aim A1 --profile default

# Compile or update the researcher-editable wiki:
aristotle compile

# Run Diogenes epistemic critique (enforces a disjoint model family by default):
aristotle critique wiki/aims/A1.md --effort high

# Query your local DuckDB catalog directly:
aristotle sql "SELECT claim_id, evidence_tier, independent_replications, statement FROM claims"
```
