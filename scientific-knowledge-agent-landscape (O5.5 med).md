# Scientific Knowledge Agents: Landscape Review and Build Plan

*Prepared October 24, 2026. Covers open-source agents and components for literature and database search, interactive knowledge-repository building, Markdown review generation, and local DuckDB storage.*

---

## 1. Bottom line

**No single open-source project does everything on the list.** The requirements are: interactive, literature plus database search, a persistent and evolving knowledge repository, Markdown reviews, learning from feedback, and local DuckDB. Today the field splits into four layers. Each has a strong open-source option. Nobody has packaged all four together for biomedicine.

| Layer | What it does | Best stepping stones |
|---|---|---|
| **1. Knowledge repository** (the "memory") | Persistent, cited Markdown pages that compound over time | Karpathy **LLM Wiki** pattern and its implementations (magi, claude-obsidian, Astro-Han skill); **vouch** (review-gated, cited claims) |
| **2. Retrieval tools** (the "hands") | Query PubMed, Europe PMC, bioRxiv, UniProt, ClinVar, etc. | **BioMCP**, **ToolUniverse**, **paper-search-mcp**, Anthropic **life-sciences PubMed plugin**, **EMBL AI Librarian** |
| **3. Evidence engines** (the "reader") | High-accuracy cited answers over a paper collection | **PaperQA2** (FutureHouse), **OpenScholar** (Ai2) |
| **4. Report writers** (the "writer") | Multi-perspective, cited long-form reviews | **STORM / Co-STORM** (Stanford), **GPT Researcher** |

**Recommendation:** don't adopt a monolithic framework. Build a thin **Claude Code harness** that uses the LLM-Wiki repository pattern as its core. Attach BioMCP plus a PubMed/Europe PMC tool over MCP. Give it a local DuckDB file through `mcp-server-motherduck`. Use PaperQA2 as a deep-reading subtool. Borrow two design ideas: the structured world model from **Kosmos**, and the human review gate from **vouch**. The closest single architectural template is **`epicsagas/research-agent`**, which uses SQLite rather than DuckDB. Section 5 has the concrete blueprint.

---

## 2. Requirements → what exists

| Requirement | Closest existing implementation | Gap |
|---|---|---|
| Literature search | BioMCP, paper-search-mcp, PubMed plugin, EMBL Librarian | Solved: commodity via MCP |
| Public database queries (UniProt, ClinVar, gnomAD, Reactome…) | BioMCP (~50 sources), ToolUniverse (600–1000+ tools) | Solved for common DBs; serpin/MEROPS-specific sources need custom tools |
| Interactive, takes feedback | Co-STORM (user can inject turns), vouch (approve/reject gate) | **Weak**: almost nothing *learns* a researcher's relevance criteria over months |
| Persistent, evolving knowledge repo | LLM Wiki pattern, magi, vouch, Kosmos world model | Good patterns exist; biomedical-specific schemas don't |
| Markdown reviews | STORM, GPT Researcher, LLM Wiki outputs | Solved |
| Local DuckDB | mcp-server-motherduck (local, read-write), vgi-scholar, dlt pipelines | **No research agent uses DuckDB natively.** You would add this layer yourself |

The two real gaps are a **feedback-learning loop** and a **DuckDB-backed knowledge store**. Those are where your own engineering adds value. The rest can be assembled.

---

## 3. Project-by-project review

### 3.1 Knowledge-repository layer

**Karpathy's LLM Wiki pattern (April 2026)**. This is the most relevant idea for your use case. It is a pattern, not a product: an agent incrementally compiles a persistent, cross-linked Markdown wiki from curated sources instead of re-deriving answers from raw chunks every time. It has three layers: an immutable `raw/` folder of sources, an LLM-owned `wiki/` folder, and a schema file such as `CLAUDE.md`. It has three operations: ingest, query, and lint. Lint means periodic health checks for contradictions, stale claims, orphan pages, and gaps. Karpathy's own setup is Claude Code plus Obsidian. That matches your existing lit_agent and Obsidian workflow almost exactly. One write-up describes the "living meta-review" use case directly: read each new paper, update the synthesis, and flag where new evidence contradicts old claims.
- Implementations to read: `Astro-Han/karpathy-llm-wiki` (single SKILL.md, Agent Skills compatible), `micuintus/llm-wiki` (minimal skill), `Pratiyush/llm-wiki` (Python CLI).

**magi (`Misaka16384/magi`)**. Described as an agent-native research workspace. It is a deterministic CLI that ingests arXiv, PDF, LaTeX, and Zotero papers into an Obsidian-compatible knowledge graph. It adds local hybrid BM25 plus vector search, claim-level provenance, and a nightly literature radar. Conceptually this is the closest match to "lit_agent plus wiki". It is arXiv-leaning; you would need to add PubMed and Europe PMC. *I verified only its project description, not its code.*

**vouch (`vouchdev/vouch`)**. A git-native knowledge base where agents *propose* claims, pages, entities, and relations, and a human approves or rejects them. Every claim must cite a content-hashed source; an uncited claim is a validation error. It provides an MCP server, a CLI, FTS5 search, an entity/relation graph, and Claude Code hooks for session recall. This is the best existing model for your "I give detailed feedback" requirement: the approve/reject decision, with its required reason, *is* the feedback signal. It is alpha software and has no biomedical domain features.

**Other references:** `AgriciDaniel/claude-obsidian` (Claude Code plus Obsidian second brain), `synpulse8-opensource/pulse8-ai-cortex-knowledge-vault` (typed knowledge graph plus MCP), `NimaChu/agent-wiki` (raw/ evidence and wiki/ synthesis layers, with a published evaluation of "evidence-closed" maintenance).

### 3.2 Retrieval and database tools

**BioMCP (GenomOncology)**. An open-source MCP server and CLI (Apache-2.0) with one consistent command grammar across literature (PubMed, PubTator3, Europe PMC, bioRxiv/medRxiv, Semantic Scholar), trials (ClinicalTrials.gov, NCI), and variants/genes (ClinVar, gnomAD, MyVariant, UniProt, Reactome, KEGG, GWAS Catalog, and more). The current build is in Rust; the Python 0.7.x line has been retired. It deduplicates identifiers across sources and returns Markdown. It also ships a Claude Code skill installer. **Highest-value single component for you.**

**ToolUniverse (Zitnik Lab, Harvard/MIT)**. An ecosystem that exposes 600 to 1000+ scientific tools (ML models, databases, APIs) to any LLM via MCP, a Python SDK, and a `tu` CLI. A Tool Finder combines keyword, embedding, and LLM search to pick tools. It is also listed as a Claude connector. Broader than BioMCP but heavier.

**paper-search-mcp (openags)**. A lightweight MCP server (MIT) for searching and downloading papers from arXiv, PubMed, PMC, bioRxiv, medRxiv, and Semantic Scholar. Good for PDF acquisition, which a downstream PaperQA2 index needs.

**Anthropic `life-sciences` plugin marketplace**. Claude Code plugins for PubMed (no account needed), Synapse, Scholar Gateway, BioRender, 10x Genomics, and Nextflow. Installed with `/plugin marketplace add anthropics/life-sciences`. The lowest-friction PubMed tool inside your existing setup.

**EMBL AI Librarian (EMBL-EBI, arXiv 2607.28229, July 2026)**. An agent-first knowledge layer over Europe PMC (40M+ records). An agent asks in natural language and gets back a compact, ranked set of citable evidence snippets rather than whole papers. It improved citation F1 by more than 16 points over agentic baselines and raised LitQA2 scores versus web search. It is model-agnostic, and code and prompts are released. Its coverage is limited to what Europe PMC indexes. Worth wiring in as the "evidence retrieval" tool; it also exploits structured fields (genes, proteins, organisms), which suits serpin work.

**Local literature mirrors:** `openalex-local` (local SQLite FTS5 mirror of OpenAlex with an MCP server); `vgi-scholar` (Query.Farm, queries OpenAlex, arXiv, and Crossref *from inside DuckDB SQL*); dltHub's OpenAlex→DuckDB pipeline scaffold.

### 3.3 Evidence engines

**PaperQA2 (FutureHouse, MIT license)**. Agentic retrieval-augmented generation over a local folder of PDFs, text, and Office files. It fetches metadata (citation counts, retraction checks) from Crossref, Semantic Scholar, and Unpaywall, and builds a tantivy full-text index. It works with any LiteLLM model, so it runs on Claude. It reported performance above PhD/postdoc level on LitQA2. The `pqa` CLI makes it easy to call as a subprocess or tool. FutureHouse notes that the open-source version can underperform its published numbers because of internal tools and API access. It now uses calendar-based versions (e.g., v2025.12.17). **Use it as the deep-reading tool your agent calls on a curated PDF set**, not as the orchestrator.

**OpenScholar (Ai2/UW, published in Nature)**. A retrieval-augmented LM over a 45M open-access paper datastore with self-feedback refinement. All code, the 8B model, the retriever, and the datastore are open. It outperformed PaperQA2 on ScholarQABench correctness. Too heavy to self-host casually, but the self-feedback loop is worth copying. Ai2's broader **Asta** ecosystem (Scholar QA, Paper Finder, AstaBench) is open-source and gives you an evaluation harness if you want to benchmark your agent.

### 3.4 Report writers

**STORM / Co-STORM (Stanford OVAL, `knowledge-storm` on PyPI)**. STORM writes Wikipedia-style cited articles through multi-perspective question asking and simulated expert interviews. **Co-STORM** is the more relevant piece for you. It runs a turn-managed discussion among LLM experts and a moderator. The user can step in with their own utterance at any turn, and the system maintains a dynamic **mind map** knowledge base that it reorganizes into a final report. That is the closest published design to "interact with me to build a knowledge repository." Retrievers and LMs are pluggable via LiteLLM. Limitations: it is a fixed pipeline, uses web search by default (you would swap in a PubMed/Europe PMC retriever), and treats each topic as a session rather than an evolving project. The README does not state the code license clearly; check before redistributing.

**GPT Researcher (Apache-2.0)**. A mature deep-research agent (v3.5.x, 2026) with hybrid web plus local-document research, a recursive "deep" mode, MCP client support, and an MCP server (`gptr-mcp`). It is also installable as a Claude skill. Good general-purpose report writer, but not biomedical-specific and without a persistent store.

### 3.5 Full "AI scientist" systems (architecture references)

**Kosmos (Edison Scientific / FutureHouse, arXiv 2511.02824)**. Commercial, not open-source, but its technical report is the best design reference for your problem. Its core is a **structured world model**: a continuously updated shared knowledge base. A literature-search agent and a data-analysis agent write summaries into it each cycle. Each cycle then queries the world model to propose the next round of tasks. Every claim in its final report links back to its originating analysis or paper. That is exactly the "evolving knowledge repository plus traceability" design you want, at a smaller scale.

**Biomni (Stanford SNAP; *Science*, July 2026)**. You already know it well. Relevant here: its **know-how library** (curated protocols and best practices loaded on demand) and MCP config support. A commercial successor, Biomni Lab (Phylo), now exists alongside the open repository. Biomni is execution-centric rather than knowledge-curation-centric, so treat your new agent as a sibling that feeds Biomni, not a replacement.

**`epicsagas/research-agent`**. A Rust CLI plus an 18-tool MCP server that indexes arXiv, Semantic Scholar, and local PDFs into a **local SQLite library**. It tracks reading progress, records coverage gaps, and saves survey reports. Analysis is "agent-native": the tools hand structured library state to the host agent, which reasons and then persists results. **This is the closest architectural template to what you described.** Swapping SQLite for DuckDB and adding biomedical sources gets you most of the way.

**Other workspaces worth skimming:**
- **ScholarAIO**: an AI-native research terminal; paper library as a reusable knowledge base; CLI plus skills for Claude Code and others.
- **research-hub / ai-research-skills (WenyuChiou)**: Zotero plus Obsidian plus NotebookLM via CLI, MCP, and REST; a staged literature-to-gap-to-project skill pipeline.
- **ARIS (Auto-Research-In-Sleep)**: Markdown-only skills, including a `/research-wiki` that counts papers, ideas, experiments, and claims, plus multi-source search across Zotero, Obsidian, and the web.
- **Open Science (feelskygit)**: a local-first desktop workbench that drives Claude Code, OpenCode, or Codex, with 24 scientific connectors and research skills.
- **K-Dense Scientific Agent Skills (arXiv 2609.00065)**: 160+ MIT-licensed SKILL.md procedures across 16 areas, including database and OpenAlex skills. Already on your radar for Biomni; reusable here unchanged.

---

## 4. DuckDB specifically

No research agent found uses DuckDB as its native store; the field defaults to SQLite (research-agent, openalex-local, vouch's FTS5) or plain Markdown. DuckDB is still a good choice for you, because you will want analytical queries across papers, claims, entities, and time ("which serpin clades gained evidence this quarter?"). Building blocks:

- **`mcp-server-motherduck`**: the open-source *local* MCP server. It works against a plain `.duckdb` file via `--db-path`, needs no cloud account, and supports read-write. (MotherDuck's hosted remote server is read-only, so use the local one.)
- **DuckDB extensions:** `fts` for full-text search over abstracts and claims; `vss` for vector similarity if you store embeddings; native Parquet I/O fits your existing TSV→Parquet pipeline.
- **vgi-scholar**: lets SQL itself call OpenAlex, arXiv, and Crossref; useful for bulk bibliometric pulls.
- **Practical caveat:** DuckDB allows only one read-write process per database file at a time. If lit_agent's weekly job and an interactive Claude Code session both try to write, one will fail on the lock. Common fixes: (a) route *all* writes through one process (the MCP server), with batch jobs writing Parquet that the server ingests; or (b) give the MCP server read-only access and have a single ingest script own writes.

---

## 5. Recommended blueprint (built on what you already have)

### 5.1 Repository layout (one per research project)

```
serpin-kb/
├── CLAUDE.md              # schema + conventions (LLM-Wiki "layer 3")
├── tasks.md               # your standing questions / search tasks
├── feedback.md            # your free-text feedback, appended per session
├── raw/                   # immutable: PDFs, abstracts, DB dumps (never edited)
├── wiki/                  # LLM-owned: entities/, concepts/, papers/, open-questions.md, index.md
├── reviews/               # summary_YYYY-MM-DD.md — dated Markdown reviews
├── kb.duckdb              # structured store (below)
└── log.md                 # append-only audit of every ingest/run
```

### 5.2 DuckDB schema (minimal)

| Table | Key columns |
|---|---|
| `papers` | pmid, doi, pmcid, title, year, journal, abstract, source, retrieved_at, retracted |
| `entities` | entity_id, type (gene/protein/serpin clade/organism/variant), canonical name, xrefs (UniProt, MEROPS, PDB) |
| `claims` | claim_id, text, status (proposed/approved/rejected/superseded), confidence, first_seen, superseded_by |
| `claim_evidence` | claim_id, pmid, snippet, support (supports/contradicts) |
| `search_runs` | run_id, task_id, query, tool, n_hits, timestamp |
| `relevance_feedback` | pmid or claim_id, your rating, reason, timestamp |
| `task_profile` | task_id, learned include/exclude terms, journals, entity weights |

`relevance_feedback` plus `task_profile` is the learning loop that no existing project provides. Your comments update weights and query terms, which shape the next `search_runs`.

### 5.3 Tools (all via MCP into Claude Code)

1. **BioMCP**: literature, variants, genes, pathways, trials.
2. **Anthropic PubMed plugin** or **paper-search-mcp**: PubMed plus PDF download.
3. **EMBL AI Librarian**: evidence-snippet retrieval from Europe PMC.
4. **mcp-server-motherduck** (local, read-write on `kb.duckdb`).
5. **PaperQA2** (`pqa`) wrapped as a tool for deep questions over `raw/` PDFs.
6. Optional: **ToolUniverse** for long-tail databases; custom tools for MEROPS / serpin-specific resources.

### 5.4 Session loop (borrowing from Kosmos, Co-STORM, and vouch)

1. **Plan:** read `tasks.md`, `task_profile`, and `wiki/open-questions.md`; propose this session's searches (Kosmos-style next-cycle proposal).
2. **Search and ingest:** run tools; write papers, entities, and evidence to DuckDB; store sources in `raw/`.
3. **Propose:** draft new or changed claims as `status='proposed'`; never auto-approve (vouch-style gate).
4. **Interact:** show you the proposals and a draft `reviews/summary_DATE.md`; you approve, reject, or comment, Co-STORM-style turn-taking.
5. **Commit:** approved claims update `wiki/` pages; feedback updates `task_profile`; git commit.
6. **Lint (weekly):** contradiction, staleness, and orphan checks, as in Karpathy's lint step.

Your existing **lit_agent** becomes step 2's scheduled ingest feed. It keeps its weekly PubMed job but writes into the same store.

### 5.5 Phased build

| Phase | Scope | Effort |
|---|---|---|
| 0 | Install BioMCP + PubMed plugin + mcp-server-motherduck in Claude Code; write `CLAUDE.md` schema from an LLM-Wiki skill | ~1 day |
| 1 | DuckDB schema + ingest script; point lit_agent output at it | days |
| 2 | Propose/approve gate + `relevance_feedback` → `task_profile` loop | 1–2 weeks |
| 3 | PaperQA2 deep-read tool; weekly lint; dated reviews | 1 week |
| 4 | Evaluate on a held-out serpin question set (LitQA2-style; AstaBench for ideas) | ongoing |

---

## 6. Caveats

- Star counts, version numbers, and tool counts above come from project pages and third-party aggregators and change quickly; verify on GitHub before committing.
- magi, vouch, and several Obsidian/Zotero workspaces are young (alpha or single-maintainer). Treat them as design references, not dependencies.
- Kosmos and Biomni Lab are commercial; only their papers (and Biomni's original open repository) are available.
- PaperQA2's open version may underperform its published benchmarks, per FutureHouse.
- If any project ingests patient-derived data (e.g., the repeat-expansion work), keep that out of any tool that calls hosted APIs, and check model data-retention terms.

---

## 7. Sources

**Knowledge-repository layer**
- [Karpathy LLM Wiki guide (Starmorph)](https://blog.starmorph.com/blog/karpathy-llm-wiki-knowledge-base-guide)
- [Karpathy's LLM Wiki: Beyond RAG (Noqta)](https://noqta.tn/en/blog/karpathy-llm-wiki-knowledge-base-beyond-rag-2026)
- [What is the LLM Wiki pattern (Medium)](https://medium.com/@tahirbalarabe2/what-is-llm-wiki-pattern-persistent-knowledge-with-llm-wikis-3227f561abc1)
- [llm-wiki skill and list of implementations (pi.dev)](https://pi.dev/packages/@micuintus/llm-wiki?page=12)
- [GitHub topic: karpathy-llm-wiki (magi, claude-obsidian, vouch, pulse8)](https://github.com/topics/karpathy-llm-wiki)
- [vouch on PyPI](https://pypi.org/project/vouch-kb/) · [vouch README](https://github.com/Tet-9/vouch)
- [Agent Wiki releases](https://github.com/NimaChu/agent-wiki/releases)

**Retrieval and database tools**
- [BioMCP guide (mcp.directory)](https://mcp.directory/blog/biomcp-complete-guide-2026) · [BioMCP on Glama](https://glama.ai/mcp/servers/vi1gu6xqx7) · [BioMCP docs summary](https://docsearch.algolia.com/mcp/docs/repo/genomoncology/biomcp)
- [ToolUniverse MCP support docs](https://zitniklab.hms.harvard.edu/ToolUniverse/en/guide/building_ai_scientists/mcp_support.html) · [ToolUniverse overview (EveryDev)](https://www.everydev.ai/tools/tooluniverse)
- [paper-search-mcp](https://mcpservers.org/en/servers/openags/paper-search-mcp)
- [Anthropic life-sciences plugin marketplace](https://www.sourcepulse.org/projects/26072286) · [Claude for Life Sciences](https://www.anthropic.com/news/claude-for-life-sciences)
- [EMBL AI Librarian (arXiv 2607.28229)](https://www.alphaxiv.org/abs/2607.28229) · [PDF](https://arxiv.org/pdf/2607.28229)
- [openalex-local quickstart](https://openalex-local.readthedocs.io/en/latest/quickstart.html)

**Evidence engines and report writers**
- [PaperQA2 GitHub](https://github.com/future-house/paper-qa) · [FutureHouse WikiCrow / PaperQA2 announcement](https://www.futurehouse.org/articles/wikicrow) · [paper-qa summary (SourcePulse)](https://www.sourcepulse.org/projects/1839713)
- [OpenScholar paper (arXiv 2411.14199)](https://arxiv.org/pdf/2411.14199)
- [Ai2 Asta announcement](https://allenai.org/blog/asta)
- [STORM GitHub](https://github.com/stanford-oval/storm) · [Co-STORM usage mirror](https://www.gitlink.org.cn/mirrors/storm) · [STORM architecture tour](https://pyshine.com/storm/)
- [GPT Researcher (PyPI)](https://pypi.org/project/gpt-researcher/) · [GPT Researcher overview](https://rywalker.com/research/gpt-researcher)

**AI-scientist systems and workspaces**
- [Kosmos technical report (arXiv 2511.02824)](https://arxiv.org/html/2511.02824v2) · [Kosmos announcement](https://edisonscientific.com/articles/announcing-kosmos)
- [Biomni in Science (Epocrates summary)](https://www.epocrates.com/online/article/stanford-open-source-ai-agent-runs-biomedical-lab-research) · [Biomni Lab / Phylo (Unite.AI)](https://www.unite.ai/?p=448533)
- [epicsagas/research-agent](https://github.com/epicsagas/research-agent)
- [ScholarAIO](https://pypi.org/project/scholaraio/) · [research-hub](https://github.com/WenyuChiou/research-hub) · [ARIS](https://github.com/wanshuiyin/auto-claude-code-research-in-sleep) · [Open Science workbench](https://github.com/feelskygit/open-science)
- [K-Dense Scientific Agent Skills](https://github.com/K-Dense-AI/scientific-agent-skills) · [paper (arXiv 2609.00065)](https://arxiv.org/html/2609.00065v2)

**DuckDB**
- [MotherDuck MCP server (remote vs. local)](https://motherduck.com/docs/sql-reference/mcp) · [local server with a .duckdb file (Squirro docs)](https://docs.squirro.com/en/latest/technical/agents/mcp-server-tools-structured-data.md)
- [vgi-scholar (DuckDB + OpenAlex/arXiv/Crossref)](https://github.com/Query-farm/vgi-scholar)
- [dlt OpenAlex → DuckDB pipeline](https://dlthub.com/context/pipeline/openalex-to-duckdb)
