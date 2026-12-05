  # Open-source scientific knowledge agents for an evolving research project

**Research date:** October 24, 2026  
**Purpose:** Identify practical starting points for an interactive research assistant that searches literature and scientific databases, maintains project knowledge, writes Markdown reviews, and preferably maintains a local DuckDB database.

## 1. Recommendation

**Yes—several open-source projects are close, but I did not verify a turnkey system that combines every requested feature.** The best starting point depends on which part you want to adopt rather than build:

| Priority | First project to evaluate | Reason |
| --- | --- | --- |
| Broad academic workflow with a local paper library | **ScholarAIO** | Agent-oriented literature infrastructure, project workspaces, ingestion, search, citations, and Markdown exports. [1] |
| A research project organized around a growing wiki | **AutoSci** | Persistent research memory and workflows extending from literature to experiments and writing; branch differences matter. [2–3] |
| General-purpose software for maintaining a local Markdown knowledge base | **OpenWiki** | Interactive agent, source connectors, local wiki updates, and portable knowledge bundles. Scientific adapters remain necessary. [4–5] |
| A small, understandable scientific-wiki prototype | **SciAI Wiki** or **LLM Wiki Agent** | Explicit ingest/query/maintenance workflows and editable Markdown; SciAI Wiki's reuse license needs clarification. [6–8] |
| A Python agent with explicit DuckDB tooling | **Agno** | Documented DuckDB and PubMed toolkits; the scientific knowledge-maintenance application must be assembled. [9–11] |

**My practical choice:** evaluate ScholarAIO and AutoSci against the same small biomedical project, then choose **one** to own the project workflow. Add BioMCP for biomedical retrieval, optionally PaperQA2 for evidence-focused document question answering, and a small DuckDB persistence layer. OpenWiki is the strongest alternative if general knowledge maintenance and software infrastructure matter more than a ready academic workflow.

These are architectural recommendations, not claims that these combinations have already been integrated or benchmarked together.

## 2. What your request actually requires

The difficult part is maintaining an evolving scientific interpretation. A useful system must persist more than a transcript or vector index:

1. **Sources:** papers, supplements, database records, identifiers, downloaded snapshots.
2. **Evidence:** specific passages, figures, tables, and structured database observations.
3. **Claims:** what the evidence supports, contradicts, or leaves unresolved.
4. **Project state:** hypotheses, researcher corrections, decisions, exclusions, and next questions.
5. **Synthesis:** living Markdown reviews that change when their supporting evidence changes.
6. **Structured data:** queryable entities, evidence relationships, quantitative measurements, and provenance.
7. **Update history:** what changed, why, and which reviews need revision.

A saved answer is useful but does not establish this complete lifecycle. Likewise, an agent's general memory is not automatically a scientific evidence repository.

**Evaluation rule used here:** a documented native feature is separated from a feature achievable through programming or an external coding agent. “Not verified” means the reviewed sources did not establish support; it does not prove that an implementation is impossible.

## 3. Capability comparison

**Legend:** Native = explicitly documented; Host = supplied by a separate coding agent; Build = custom integration needed; Partial = relevant capability with material limitations. Each row is supported by its cited project documentation.

| Project | Agent type / execution style | Literature discovery | Scientific database access | Interactive use | Persistent knowledge | Markdown | Local DuckDB |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ScholarAIO [1] | Host-agent academic harness; execution style inherited from host | Native | Build for domain databases | Host | Paper library and project workspaces | Native ingestion/export; reviews via host | Build; not verified as native |
| AutoSci [2–3] | Host-agent research workflow with persistent wiki; branch-dependent | Native workflows | Build for project-specific sources | Host | Research wiki and project artifacts | Wiki-oriented | Build |
| OpenWiki [4–5] | Tool-using wiki agent/workflow (Deep Agents); optional host integration | Web connector; scholarly adapter needed | Custom MCP connector | Native/host | Native local wiki | Native | Build; connector retrieval is read-only |
| SciAI Wiki [6–7] | Host-agent scientific-wiki skills; no independent execution loop | Build/host tools | Build | Host | Scientific wiki | Native | Build |
| LLM Wiki Agent [8] | Host-agent wiki skills; no independent execution loop | Host tools | Build | Host | Interlinked wiki | Native | Build |
| Scrinium [12–13] | Agent-facing CLI/library infrastructure; execution inherited from host | OpenAlex/arXiv workflows | Build for biomedical sources | Host | Local library and workspaces | Native | Build; documented index is SQLite |
| PaperQA2 [14] | Tool-calling agentic RAG (search → evidence → answer) | Local corpus search; discovery adapter needed | Metadata services, not broad biology queries | CLI/Python; conversational wrapper useful | Document and answer indexes | Citation-backed text; file wrapper useful | Build |
| BioMCP [15–16] | Tool provider (CLI/MCP), not a standalone agent | Native biomedical article search | Native biomedical tools | Through host | Retrieval component | Host writes reviews | Build |
| Biomni [17] | **CodeAct** biomedical agent with retrieval-augmented planning [37] | Biomedical tool environment | Broad biomedical environment | Native task interface | Custom project knowledge layer needed | Agent-generated files possible | Build |
| GPT Researcher [18] | Planner–executor research workflow; optional multi-agent orchestration | Web/local-document research | Custom tools | Research app/API | Report/context persistence; curated wiki needs work | Native report output | Build |
| Co-STORM [19] | Collaborative multi-agent curation with retrieval | Search-based | Custom retriever | Native collaborative discourse | Evolving mind map within workflow | Article/report generation | Build |
| Open Notebook [20] | RAG notebook/chat application; not a general CodeAct agent | Primarily supplied content | Custom integration | Native source-grounded chat | Notebooks, sources, notes | Custom export/workflow assessment needed | Not verified |
| Agno [9–11] | Configurable agent framework; tool-calling by default, code tools optional | PubMed/arXiv toolkits | Add tools/MCP | Programmable agent | Framework facilities; domain schema needed | Agent output; file tools needed | **Native SQL toolkit** |
| OpenScholar [21–22] | Scientific RAG with iterative retrieval/self-feedback | Scientific retrieval | Not a general biology database agent | Query interface | Retrieval corpus, not project curation | Citation-backed answers | Build |
| LightRAG [23] | Graph/vector RAG infrastructure; not a standalone action agent | Ingestion/retrieval component | Custom tools | Application layer needed | Graph/vector knowledge store | Input support; reviews via application | Not verified as native |

For the DuckDB column, the important distinction is **running SQL** versus **maintaining a trustworthy research database**. Even a native SQL toolkit does not define evidence schemas, deduplication, migrations, conflict handling, or review invalidation.


### 3.1 What these agent types mean

**These labels describe several dimensions, not mutually exclusive species of agent.** The new column reports the dominant documented architecture or the role of the project. Where a project is a harness or tool provider, assigning it a specific execution algorithm would be misleading.

| Term | What it describes | Typical behavior | Examples and qualifications |
| --- | --- | --- | --- |
| **CodeAct / code-action agent** | Action representation | Generates executable code, runs it, observes results, and adapts subsequent actions | Biomni-A1; original CodeActAgent; smolagents `CodeAgent`; OpenHands CodeAct variants. [37–40] |
| **Structured tool-calling agent** | Action interface | Calls named functions with schema-constrained arguments, often JSON | PaperQA2's search/evidence tools; typical Agno configurations; smolagents `ToolCallingAgent`. [9–11,14,39] |
| **ReAct-style agent** | Control/reasoning pattern | Alternates reasoning, action, and observation | A broad pattern that can be combined with code actions or structured tools; not an exclusive alternative to CodeAct. [38,41] |
| **Planner–executor workflow** | Task organization | Plans subtasks, executes searches or analyses, then synthesizes results | GPT Researcher; the planner and executor can use the same underlying model. [18] |
| **Multi-agent system** | Coordination | Assigns roles to several agent instances, such as researcher, moderator, and writer | Co-STORM and optional GPT Researcher configurations; each agent still needs its own action interface. [18–19] |
| **Agentic RAG** | Retrieval strategy | Adaptively searches, gathers evidence, and revises an answer | PaperQA2; scientific retrieval/self-feedback in OpenScholar. Ordinary retrieve-once RAG need not be an agent. [14,21–22] |
| **Host-agent harness / skills** | Software role | Supplies project instructions, state, and procedures to another agent | ScholarAIO, AutoSci, SciAI Wiki, LLM Wiki Agent, and Scrinium; code execution depends on the selected host. [1–2,6–8,12] |
| **Tool provider / retrieval component** | Software role | Exposes data access or retrieval to an agent | BioMCP supplies tools; LightRAG supplies graph/vector retrieval. Neither label implies an independent reasoning/action loop. [15,23] |

**CodeAct means using code to take actions, not simply writing code as an output.** For example, the agent can generate Python that searches sources, loops over results, normalizes identifiers, and writes validated records. A tool-calling agent can accomplish the same task through dedicated search, normalization, and database tools. The difference is how actions are expressed and composed. [38–39]

There is also overlap at the implementation level: OpenHands' CodeAct 2.1 announcement describes both code execution and function calling. A structured call can carry executable code to an interpreter, so “uses function calling” does not rule out CodeAct behavior. [40]

### 3.2 Which other CodeAct agents are worth referencing?

- **Original CodeActAgent:** the reference project accompanying *Executable Code Actions Elicit Better LLM Agents*. Best for understanding the architecture and its original evaluation. [38]
- **Hugging Face smolagents `CodeAgent`:** a practical code-action implementation. The same library also provides `ToolCallingAgent`, making it especially useful for comparing the two action styles with similar tools and models. It is an additional framework candidate for a custom scientific agent; it does not supply your project repository or scientific database schema automatically. [39]
- **OpenHands CodeAct agents:** explicit examples of CodeAct applied to software tasks. Refer to a named implementation/version rather than assuming every current OpenHands configuration uses the same architecture. [40]

I would describe coding assistants such as Codex, Claude Code, and OpenCode as **general tool-using coding agents with code/shell execution** unless a particular implementation explicitly identifies itself as CodeAct. Their ability to execute Python does not alone establish identity with the original CodeAct architecture.

**Implication for your project:** CodeAct is attractive for ad hoc bioinformatics, identifier harmonization, SQL, and analysis. Structured tools are attractive for repeated literature searches and validated repository writes. A hybrid is a sensible design: use code for flexible analysis and dedicated tools for accepting evidence, recording corrections, and updating canonical DuckDB tables. This is a design recommendation, not a demonstrated ranking of the projects.

## 4. The closest starting points

### 4.1 ScholarAIO — best first trial for the academic workflow

Repository: [ZimoLiao/scholaraio](https://github.com/ZimoLiao/scholaraio)  
License: **MIT**. [1]

ScholarAIO supplies an academic workflow around an existing coding agent. Its documented features include PDF-to-Markdown conversion, hybrid library search, citation exploration, layered reading, project workspaces, reference-manager imports, and exports including Markdown and BibTeX. The agent provides reasoning and orchestration. [1]

**Why I would trial it:** the paper-library plumbing is substantial work that you would otherwise rebuild. It is a plausible foundation when papers and project-scoped evidence are central.

**Remaining work:** a claim/evidence model, biomedical database adapters, and DuckDB synchronization. Its documentation discusses SQLite stores; I found no verified native DuckDB project repository. Keep its operational storage intact initially and attach DuckDB as a separate structured research layer. [24]

**Decision:** strongest initial candidate for a literature-centered implementation. Verify the actual release and host-agent integration you intend to use before adopting the entire workflow.

### 4.2 AutoSci — closest ambitious research-wiki platform

Repository: [PKU-DAIR/AutoSci](https://github.com/PKU-DAIR/AutoSci)  
License: **MIT**. [2]

AutoSci explicitly organizes research around persistent memory and a wiki. Its paper separates reusable knowledge from active project artifacts and describes literature, experiment, writing, and feedback workflows. [3]

**Critical branch distinction:** the repository describes `main` as the stable Claude Code version, with separate Codex and OpenCode previews. The full paper system is on the `paper` branch/tag `arxiv-v1`. The previews' daily-arXiv automation is recommendation-oriented; do not assume unattended wiki ingestion or identical functionality across branches. [2]

**Why evaluate it:** its research-memory concept closely matches an evolving project, particularly if you later want experiments and analysis connected to literature.

**Remaining work:** biomedical source coverage, evidence-quality validation, and DuckDB. The broader lifecycle can also add complexity you do not initially need.

**Decision:** compare directly with ScholarAIO. Prefer AutoSci if its wiki and project-state handling outperform the simpler library-centered approach in your own pilot.

### 4.3 OpenWiki — strongest general Markdown-maintenance alternative

Repository: [langchain-ai/openwiki](https://github.com/langchain-ai/openwiki)  
License: **MIT**. [4]

OpenWiki offers code and personal-knowledge modes, interactive use, Markdown generation, updates, search, and coding-agent integrations. Its personal mode can consume web search and configured MCP sources. Its documentation describes Open Knowledge Format bundles and a local visualizer. [4–5]

**Important limitation:** the repository explicitly restricts its Grounded Claims mechanism to repository code evidence. Connector-derived facts do not currently receive that same claim-verification guarantee. Do not assume a PubMed connector would automatically produce scientifically verified claims. Its custom-MCP ingestion permits explicitly safe, read-only tools, so database writeback needs a separate integration. [4]

**Why evaluate it:** it offers reusable maintenance software rather than only a prompt recipe.

**Decision:** attractive if you want an extensible knowledge engine. Budget for scholarly ingestion, source-level evidence anchors, scientific review templates, and DuckDB writes.

### 4.4 SciAI Wiki — closest minimal scientific-knowledge pattern

Repository: [cnpem/sci-ai-wiki](https://github.com/cnpem/sci-ai-wiki)  
License: **not established in the inspected repository view**; clarify before redistributing or incorporating its code. [6]

SciAI Wiki preserves scientific context in linked Markdown and provides ingestion, query, lint, and review routines. Its tutorial includes discussion with the researcher during ingestion, persistent schema/index/log files, and categories for papers and concepts. [6–7]

**Why it matters:** this is an unusually direct reference for “interact with me, then update the research knowledge.”

**Remaining work:** automated discovery, database connectors, structured evidence tables, and DuckDB. A successful lint pass checks document structure; it does not validate the science.

**Decision:** excellent design reference and small pilot substrate, subject to license clarification. For a clearly licensed generic implementation, consider LLM Wiki Agent.

### 4.5 LLM Wiki Agent — simplest clearly licensed wiki foundation

Repository: [SamurAIGPT/llm-wiki-agent](https://github.com/SamurAIGPT/llm-wiki-agent)  
License: **MIT**. [8]

It uses a coding agent to ingest sources and maintain linked Markdown, source/entity/concept pages, a living overview, logs, and maintenance reports. It supports natural-language workflows across multiple agent hosts. [8]

**Fit:** easy to inspect and customize. It supplies a knowledge-maintenance workflow rather than scientific retrieval infrastructure.

**Decision:** a sensible lightweight starting point if you are comfortable adding BioMCP and a Python database adapter. Treat contradiction detection as a suggestion requiring evidence inspection.

### 4.6 Scrinium — an alternative literature infrastructure

Documentation: [Scrinium](https://wszqkzqk.github.io/scrinium/)  
Repository: [wszqkzqk/scrinium](https://github.com/wszqkzqk/scrinium)  
License: **not independently verified in this review**. [12]

Scrinium identifies itself as a hard fork of ScholarAIO. Its current documentation emphasizes Markdown ingestion, supplements, citation graphs, OpenAlex discovery, project workspaces, and a CLI used by a coding agent. It makes no in-framework LLM or embedding calls. [12]

The architecture documents SQLite FTS5 indexes and Markdown/JSON source storage. It also states that older FAISS/topic-model artifacts are no longer used. Do not infer its current retrieval design from older ScholarAIO documentation. [13]

**Decision:** worth a side-by-side trial if you prefer deterministic CLI infrastructure with agent-led interpretation. Confirm licensing, migration behavior, and current release health first.

## 5. Components worth reusing

### PaperQA2 — evidence-focused literature answering

[Future-House/paper-qa](https://github.com/Future-House/paper-qa), **Apache-2.0**. [14]

PaperQA2 provides agentic retrieval, evidence gathering, contextual summarization, and citation-backed answers over a local scientific-document corpus. It preserves indexes and previous answers and supports different model providers.

A crucial nuance: its documented `SearchPapers` workflow queries a local file index. Metadata services do not turn it automatically into comprehensive live PubMed discovery.

**Use it as:** a specialist answering service over selected papers. Save the answer and evidence references into your project schema through an adapter. It does not establish a complete living-wiki/DuckDB workflow.

### BioMCP — biomedical search and database access

[genomoncology/biomcp](https://github.com/genomoncology/biomcp), **MIT**. [15]

BioMCP exposes a CLI and MCP server for biomedical sources, including literature, variants, genes, trials, proteins, and pathways. Its source registry includes resources such as ClinVar, gnomAD, UniProt, and Reactome. [15–16]

**Use it as:** the retrieval layer feeding your research workspace. Save the original response, source identifiers, query, and retrieval date before extracting claims.

For repeat-expansion research, gene/variant coverage does not establish coverage of every STR catalog or repeat annotation. Plan separate adapters for project-specific catalogs and local tables.

### Biomni — biomedical execution environment

[snap-stanford/Biomni](https://github.com/snap-stanford/Biomni), **Apache-2.0**. [17]

Biomni supplies a biomedical tool/data environment and natural-language task execution. Its configuration supports several model providers, including custom endpoints.

**Use it as:** an analysis and biomedical task executor attached to a persistent knowledge layer. Generated analyses should be ingested as versioned project artifacts with their input datasets and code.

Its documented task interface does not by itself establish durable claim-level project curation. Add that explicitly rather than assuming agent execution logs provide scientific memory.

### K-Dense scientific-agent-skills — reusable scientific workflows

[K-Dense-AI/scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills), **MIT**. [25]

The collection includes literature lookup/review, scientific writing, document processing, and database-specific skills for coding agents.

**Use it as:** a source of selected procedures and adapters. Skills are instructions and supporting assets, not a complete repository application. Some procedures depend on external services with their own credentials or terms. Select a small relevant subset and validate it rather than loading everything.

### Agno — clearest documented DuckDB starting point

[agno-agi/agno](https://github.com/agno-agi/agno), **Apache-2.0**. [9]

Agno's `DuckDbTools` documents persistent `db_path`, existing connections, read-only mode, SQL execution, local-file loading, exports, and full-text tools. Its PubMed toolkit exposes article search and expanded citation fields. [10–11]

**Use it as:** a Python application framework when you want explicit tools and control over persistence. Start with read-only analytical tools and a separate validated write function.

This is the best fit when **DuckDB is a primary requirement**, but it requires more application engineering than a wiki-oriented project. Database tool support is not the same as a scientific curation system.

## 6. Similar projects to reference, with their boundaries

| Project | What to borrow | Why it is not my first choice for the whole system |
| --- | --- | --- |
| **GPT Researcher**, Apache-2.0 [18] | Web/local-document research and cited Markdown reports | Needs a project knowledge schema and revision lifecycle |
| **STORM / Co-STORM**, MIT [19] | Perspective-driven research, human steering, evolving mind map | Collaborative curation is closer to a session workflow than a complete long-term scientific repository |
| **Open Notebook**, MIT [20] | Self-hosted notebook UX, source-grounded conversation, notes and search | Specialized discovery, DuckDB writes, and reproducible Markdown review maintenance need assessment/integration |
| **OpenScholar**, Apache-2.0 code [21–22] | Scientific retrieval, citation synthesis, and evaluation methods | Research implementation and retrieval corpus rather than a personal project-maintenance application |
| **LightRAG**, MIT [23] | Graph/vector retrieval with incremental updates and selective deletion | Retrieval and graph storage do not supply scientific evidence governance |
| **Cognee** [26] | Long-term agent memory and graph-based organization | Treat as a memory component; native DuckDB was not verified in the reviewed official material |
| **qmd** [27] | Local Markdown search, CLI/MCP retrieval | Search index, not literature discovery or knowledge curation; documented storage is SQLite |
| **Docling**, MIT code [28] | Local document parsing and Markdown/structured exports | Parsing component; extracted tables and evidence anchors still require QA |
| **LangGraph** [29] | Resumable workflows, thread checkpoints, cross-thread stores | Persistence mechanisms need a scientific schema and application |
| **ResearchPilot** [30] | Local-first literature workflow and persisted history | Its paper explicitly identifies abstract-only extraction and missing citation verification as limitations |
| **Community Kosmos implementation** [31–32] | Hypothesis/evidence orchestration and analysis loops | Independent adaptation; do not transfer original Kosmos results to this repository |
| **Science Data Lake** [33–34] | Scholarly datasets and SQL views over DuckDB/Parquet | Data infrastructure rather than an interactive agent; full snapshots are large and source licenses differ |

**Especially relevant DuckDB reference:** Science Data Lake directly demonstrates scholarly metadata integration using DuckDB and Parquet. Its paper and current README describe different corpus snapshots/counts; use a pinned manifest when comparing or reproducing results. Start with a project subset rather than mirroring the whole corpus. [33–34]

**Especially relevant conceptual reference:** Karpathy's LLM Wiki pattern distinguishes immutable raw sources, a maintained Markdown wiki, and agent instructions governing updates. It is an idea/design document, not a scientific agent package or validation study. [35]

## 7. Recommended implementation architecture

Everything in this section is a **proposed design**, not a native feature claim for any single project.

### 7.1 Use one curator and several bounded tools

Select one owner of wiki updates: your host coding agent, AutoSci, or OpenWiki. Literature tools, biomedical tools, and analysis agents return evidence/artifacts to that owner. Avoid giving several independent systems authority to rewrite the same pages.

```mermaid
flowchart TD
    U["Researcher"] <--> C["Project curator"]
    C --> T["Search and analysis tools"]
    T --> R["Versioned source snapshots"]
    R --> E["Validated evidence records"]
    E --> D["DuckDB research tables"]
    E --> W["Markdown knowledge and reviews"]
    C <--> W
    C <--> D
```

A Git repository can version text, schemas, and scripts. Store original documents and large datasets separately with stable paths and checksums. Keep reproducible Parquet/JSON exports and backups of the database; a binary DuckDB file is not a useful text diff.

### 7.2 Give Markdown and DuckDB distinct ownership

Use **DuckDB as the authority for structured evidence and observations**. Use **Markdown as the authority for researcher commentary, scientific interpretation, and narrative reviews**.

Machine-generated tables within Markdown should be regenerated from named SQL queries. Human edits to generated tables should flow through a correction/import operation; they should not silently create competing facts.

Suggested logical collections:

| Collection | Essential fields |
| --- | --- |
| Sources | Internal ID; DOI/PMID/PMCID/accession; source type; version; title; URL; retrieval time; checksum; full-text availability |
| Evidence | Evidence ID; source ID/version; page/section/table or record locator; excerpt/value; extraction method; verification status |
| Claims | Claim ID; scoped statement; organism/tissue/context; status; curator notes |
| Claim–evidence links | Claim ID; evidence ID; supports/contradicts/qualifies; review status |
| Entities | Canonical gene/protein/locus/disease IDs; aliases; namespace |
| Observations | Entity/locus; measurement; units; sample/context; dataset version; evidence ID |
| Search runs | Exact query; provider; filters; searched-at time; pagination/completeness; returned identifiers |
| Decisions | Researcher correction or decision; rationale; affected claims/pages; timestamp |
| Review dependencies | Review/page ID; claim/evidence versions; stale/current status |
| Update events | Run ID; operation; input/output hashes; validation result; changed artifacts |

A confidence score can help triage, but keep **source quality, extraction confidence, and researcher acceptance separate**. They answer different questions.

### 7.3 Preserve evidence across the entire update cycle

A robust “update the project” operation should:

1. Re-run saved searches with explicit date windows and recorded filters.
2. Deduplicate by identifiers, then handle preprint/published versions explicitly.
3. Save source responses and legal full text where available.
4. Extract evidence with locators; label abstract-only evidence.
5. Propose claim additions, qualifications, and contradictions.
6. Apply researcher corrections as durable decisions.
7. Update structured records through validated transactions.
8. Mark dependent reviews stale, then revise the affected sections.
9. Validate citations, identifiers, links, and generated tables.
10. Record a change summary and preserve the previous accepted state.

“New paper found” and “old conclusion overturned” must remain different events. Scientific disagreement can reflect different organisms, assays, populations, or experimental conditions.

### 7.4 Handle DuckDB writes deliberately

For a local deployment, a single process owning writes is a straightforward design. Other workers can submit structured change requests; readers can query through the owner or use exported snapshots.

DuckDB's current documentation distinguishes in-process single-writer-process access from newer client/server options. It documents multi-process native-format writing through Quack and an alternative DuckLake/PostgreSQL architecture. Therefore, the blanket statement “DuckDB cannot support multiple processes writing” is outdated. A simple local project still does not need that complexity. [36]

Database transactions do not atomically include Markdown files. Use a run journal:

- Stage structured changes and rendered Markdown under a run ID.
- Validate both before acceptance.
- Commit database changes, then replace staged files.
- Record finalization; recover or rerender if interrupted.
- Keep review dependencies so a partially completed update is detectable.

Expose narrow tools such as `upsert_source`, `add_evidence`, `link_claim_evidence`, and `record_decision`. Free-form SQL is useful for exploration; validated functions are better for recurring knowledge updates.

### 7.5 Keep conversational state separate from scientific state

Persist a short project brief, open questions, decisions, and review status after each substantive session. On a fresh session, retrieve those and relevant evidence before answering.

LangGraph illustrates the distinction: checkpoints preserve thread state, while stores hold application-defined cross-thread memory. Neither automatically supplies a scientific evidence model. [29]

## 8. Biomedical pilot: how I would test the candidates

A good pilot could concern **5′ UTR repeat expansions and candidate disease loci**, or a narrower serpin question. The following are proposed evaluation tasks, not biological claims.

Use approximately **25–50 papers**, including supplements and known disagreements, plus **two or three database snapshots**. Include a few records that you have already checked manually.

### Required demonstrations

| Test | What a successful system must show |
| --- | --- |
| Literature discovery | Recover a preselected set of relevant papers and explain missed items |
| Full-text grounding | Resolve a claim to its original passage, table, or figure |
| Structured joins | Join literature findings to local biological records with stable IDs |
| Duplicate handling | Avoid counting a preprint and its published article as independent evidence |
| Interactive correction | Preserve your correction in a new session and revise dependent outputs |
| Contradiction handling | Retain competing findings with biological context |
| Incremental update | Ingest new evidence without rewriting unrelated pages |
| Markdown review | Produce a readable review with real citations and query-derived tables |
| DuckDB persistence | Reopen the database and reproduce the reported table |
| Failure recovery | Resume an interrupted update without duplicate claims or lost provenance |

For repeat data, explicitly track genome assembly, coordinate convention, transcript/UTR definition, repeat motif normalization, allele units, source version, and whether a disease association is established or hypothetical. These fields should be part of the project schema rather than left to agent memory.

### Suggested acceptance gates

These are **proposed targets**, not measured performance:

- Every material review claim links to at least one inspectable evidence record.
- No fabricated DOI/PMID in the manually checked pilot output.
- All generated comparison tables reproduce from stored queries and snapshots.
- All researcher corrections survive a fresh session.
- Re-ingesting unchanged sources produces no duplicate accepted records.
- New conflicting evidence flags affected conclusions rather than silently replacing them.
- An unavailable API is reported as incomplete coverage, not “no evidence exists.”

Also record time, API expenditure, extraction failures, and the number of corrections required. Compare systems on the same corpus and model where practical.

## 9. Adoption sequence

### First: validate the knowledge workflow

Trial ScholarAIO and AutoSci separately. If neither provides a satisfactory review/update loop, trial OpenWiki or the lighter LLM Wiki Agent approach.

Keep initial scope to literature, evidence, questions, and a single living review. Exclude autonomous experiments and elaborate graph infrastructure until the evidence workflow works.

### Second: add structured persistence

Implement the source/evidence/claim schema in DuckDB. Import a small biological dataset and prove a literature-to-database join. Generate one Markdown table from SQL and make its provenance visible.

### Third: add controlled updates

Implement saved searches, idempotent ingestion, correction persistence, stale-review detection, and recovery. Scheduling is useful only after the same update operation behaves reliably when invoked manually.

### Fourth: scale retrieval only when needed

Add specialist document QA, hybrid search, or graph retrieval when measured failures justify it. A modest repository can begin with metadata filters, keyword search, and targeted reading. A graph visualization is useful for navigation but does not establish that its edges are scientifically correct.

## 10. Open-source, deployment, and maintenance considerations

- **Software license, model license, and data rights are separate.** Open-source orchestration can call proprietary paid models. A local installation can still send text to remote inference or parsing services.
- **Clearly licensed starting points exist.** ScholarAIO, AutoSci, OpenWiki, LLM Wiki Agent, and BioMCP publish MIT licenses; PaperQA2 and Biomni publish Apache-2.0 licenses. [1–2,4,8,14–15,17]
- **Unverified licensing is an adoption question.** I did not establish a reuse license for SciAI Wiki or independently verify Scrinium's license during this review.
- **Pin the tested release/commit and branch.** Several candidates change quickly; AutoSci in particular documents materially different runtime branches. [2]
- **Use local inference after testing tool behavior.** Endpoint compatibility does not establish reliable structured extraction, citation use, or multi-step curation.
- **Check difficult documents.** Tables, supplements, scanned PDFs, and figures can contain the evidence that abstracts omit.
- **Scope the evidence corpus.** Full bibliographic databases, abstract collections, and legally available full text have different coverage. Record what was actually searched.

Before adoption, run the pilot on the target operating system and inspect installation, issue history, releases, and relevant tests. This report is documentation-based research; I did not install or benchmark these projects. Visible repository activity is not a production-readiness assessment.

## 11. Final selection guidance

**Choose ScholarAIO** if you want the shortest path to a substantial local academic library operated by an agent.

**Choose AutoSci** if persistent research memory, hypotheses, experiments, and writing should share one project workflow, and you accept branch-specific limitations.

**Choose OpenWiki** if a maintained Markdown knowledge engine is your priority and you are willing to add scientific ingestion and evidence validation.

**Choose Agno plus a custom repository layer** if Python programmability and DuckDB control are more important than obtaining a ready-made research workflow.

For a biomedical implementation, my preferred direction is:

**One project curator + BioMCP retrieval + optional PaperQA2 document QA + local DuckDB evidence tables + a versioned Markdown wiki.**

The integration gap is manageable, but its center is evidence provenance and update semantics—not merely adding an LLM or a SQL connection.

## 12. Primary sources

Sources below were consulted on October 24, 2026. Repository links are moving targets; use pinned commits for implementation.

1. [ScholarAIO repository and README](https://github.com/ZimoLiao/scholaraio).
2. [AutoSci repository, status, and runtime branch boundaries](https://github.com/PKU-DAIR/AutoSci).
3. [AutoSci: A Memory-Centric Agentic System for the Full Scientific Research Lifecycle](https://arxiv.org/abs/2605.31468).
4. [OpenWiki repository, connector rules, and Grounded Claims boundaries](https://github.com/langchain-ai/openwiki).
5. [OpenWiki official documentation](https://docs.langchain.com/oss/openwiki/overview).
6. [SciAI Wiki repository and workflow descriptions](https://github.com/cnpem/sci-ai-wiki).
7. [SciAI Wiki protocol/tutorial](https://github.com/cnpem/sci-ai-wiki/blob/main/protocol.md).
8. [LLM Wiki Agent repository](https://github.com/SamurAIGPT/llm-wiki-agent).
9. [Agno repository](https://github.com/agno-agi/agno).
10. [Agno DuckDB toolkit documentation](https://docs.agno.com/tools/toolkits/database/duckdb).
11. [Agno PubMed toolkit documentation](https://docs.agno.com/tools/toolkits/search/pubmed).
12. [Scrinium official documentation](https://wszqkzqk.github.io/scrinium/).
13. [Scrinium architecture and storage](https://wszqkzqk.github.io/scrinium/guide/architecture/).
14. [PaperQA2 repository and README](https://github.com/Future-House/paper-qa).
15. [BioMCP repository](https://github.com/genomoncology/biomcp).
16. [BioMCP source registry](https://github.com/genomoncology/biomcp/blob/main/docs/reference/data-sources.md).
17. [Biomni repository](https://github.com/snap-stanford/Biomni).
18. [GPT Researcher repository](https://github.com/assafelovic/gpt-researcher).
19. [STORM and Co-STORM repository](https://github.com/stanford-oval/storm).
20. [Open Notebook repository](https://github.com/lfnovo/open-notebook).
21. [OpenScholar official implementation](https://github.com/AkariAsai/OpenScholar).
22. [OpenScholar research paper](https://arxiv.org/abs/2411.14199).
23. [LightRAG repository](https://github.com/HKUDS/LightRAG).
24. [ScholarAIO migration specification and SQLite storage context](https://github.com/ZimoLiao/scholaraio/blob/main/docs/design-docs/migration-mechanism-spec.md).
25. [K-Dense scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills).
26. [Cognee repository](https://github.com/topoteretes/cognee).
27. [qmd local search](https://github.com/tobi/qmd).
28. [Docling document processing](https://github.com/docling-project/docling).
29. [LangGraph persistence documentation](https://docs.langchain.com/oss/python/langgraph/persistence).
30. [ResearchPilot paper, including stated limitations](https://arxiv.org/abs/2603.14629).
31. [Independent Kosmos adaptation](https://github.com/jimmc414/Kosmos).
32. [Original Kosmos research paper](https://arxiv.org/abs/2511.02824).
33. [Science Data Lake repository and source licensing](https://github.com/J0nasW/science-datalake).
34. [Science Data Lake paper](https://arxiv.org/abs/2603.03126).
35. [Karpathy's LLM Wiki design pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f).
36. [DuckDB current concurrency documentation](https://duckdb.org/docs/2.0/connect/concurrency).


37. [Biomni paper: Biomni-A1 architecture and CodeAct foundation](https://biomni.stanford.edu/paper.pdf).
38. [Original CodeAct paper: Executable Code Actions Elicit Better LLM Agents](https://arxiv.org/abs/2402.01030).
39. [Hugging Face smolagents: CodeAgent and ToolCallingAgent](https://huggingface.co/docs/smolagents/en/index).
40. [OpenHands CodeAct 2.1: code execution and function calling](https://www.openhands.dev/blog/openhands-codeact-21-an-open-state-of-the-art-software-development-agent).
41. [ReAct: Synergizing Reasoning and Acting in Language Models](https://arxiv.org/abs/2210.03629).

Additional open-source host option: [OpenCode](https://github.com/anomalyco/opencode), MIT. An open-source host does not require using an open-weight model, and changing hosts does not guarantee that a research framework's skills behave identically.

