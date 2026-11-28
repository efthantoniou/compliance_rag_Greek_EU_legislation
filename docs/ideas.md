# Ideas — deferred work

Not scheduled yet. Measure each against `eval_data/ground_truth_eurlex.yaml`
(`eval-run --db eurlex`) before and after.

## Ask conversations

- **Conversations end on reload.** The browser holds them in memory; keeping them
  in `localStorage` (or server-side) would let a user come back to one.
- **MCP `ask_legislation` is single-turn.** MCP clients keep their own conversation
  and can restate the question; a `history` argument would pass it through.
- **Multi-turn eval cases.** The eval set is single-turn; follow-up cases (with a
  scripted first turn) would measure how well the planner resolves references.

## Retrieval quality

- **Full-text search needs every query word.** `text @1@ $q` matches only passages
  containing all terms: one or two words give 50 hits, four words 6, a natural
  nine-word question 0 (measured 2026-11-28). For real questions hybrid search is
  therefore vector-only. Try OR semantics, or query the full-text index with the
  question's key terms only.
- **Widely quoted acts get crowded out.** Regulation 1830/2003 was not returned
  for a GMO labelling question, and Directive 2005/36 ranked #6 for professional
  qualifications: later acts quote their titles verbatim and fill the 50-passage
  rerank pool. Options: cap passages per act before reranking, a larger
  `SEARCH_POOL`, favour an act's own title/articles over passages that cite it.
- **Nearby-but-wrong acts score too high.** Bus passengers 92% for an air
  question; Norway pout (σύκο Νορβηγίας) 90–94% for North Sea cod. The 0.55 cutoff
  does not catch them; a EUROVOC topic mismatch penalty might.
- **Prefer acts in force when ranking.** The agent now sees each act's status and
  is told to flag repealed ones, but ranking ignores it. A small boost for acts in
  force and for newer amendments, measured on the eval set.

## Corpus

- **Refresh the EUROVOC hierarchy.** `data/eurovoc_hierarchy.json` is fetched once
  and never refreshed. EUROVOC publishes new releases; descriptors added since would
  map to no level_1–3 labels in acts added by `eurlex-update`. Refetch it yearly
  (delete the file) or when `ingest-eurlex` reports unnamed label ids.
- **Corrigenda and replaced texts.** `eurlex-update` adds new acts but never
  re-downloads a stored act whose text EUR-Lex later corrected.

- **OCR for PDF-only acts** whose text layer is missing (skipped today and counted
  in the ingest summary), e.g. with `ocrmypdf`.

## UI

- **Topic badges are pill-shaped**, which DESIGN.md rules out ("nothing is
  pill-shaped except status dots"). The act-status badge already uses 3px.
