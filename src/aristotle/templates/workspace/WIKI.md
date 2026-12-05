# Wiki Editorial & Provenance Conventions (`WIKI.md`)

1. **Verifiable Citations Only:** Every factual scientific claim in `wiki/` must carry a footnote (`[^claim_id]`) resolving to a mechanically verified quote in `kb.duckdb` and `raw/aims/`.
2. **Explicit Evidence Tiers:** Distinguish `[Tier 1: Independently Verified]` findings from `[Tier 2A: Single-Group]`, `[Tier 2B: Unfollowed Primary]`, `[Tier 3: Preliminary / Preprint]`, and `[Contested]` claims. Never average away genuine experimental contradictions.
3. **Protected Researcher Edits:** Direct edits you make to `wiki/*.md` are hashed and protected across recompiles.
4. **Inline Feedback Callouts:** Add Obsidian callouts anywhere to steer the next run:
   ```markdown
   > [!feedback]
   > Focus on crystal structures < 2.5 Å and exclude plant homologs.
   ```
