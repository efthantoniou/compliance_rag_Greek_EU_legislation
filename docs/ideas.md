# Ideas — deferred work

Not scheduled yet. Measure each against `eval_data/ground_truth_eurlex.yaml`
(`eval-run --db eurlex`) before and after.

## Next up (planned by the user)

- **Keep the corpus current.** A scheduled job (cron/systemd timer) running
  `eurlex-download --from <this year>` then `ingest-eurlex --year <this year>`.
  `ingest-eurlex` replaces acts by CELEX id, so reruns are safe. Also refresh the
  in-force flag of older acts: repeals change it without a new act in that year.
- **Follow-up questions in Ask.** Ask is single-turn; "and what about trains?"
  should reuse the conversation.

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

- **OCR for PDF-only acts** whose text layer is missing (skipped today and counted
  in the ingest summary), e.g. with `ocrmypdf`.

## UI

- **Topic badges are pill-shaped**, which DESIGN.md rules out ("nothing is
  pill-shaped except status dots"). The act-status badge already uses 3px.
