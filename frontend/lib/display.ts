// Pure display helpers for the views, kept here so they can be unit-tested.

import type { RetrievedDocument } from "./sse";

// Cross-encoder relevance in [0, 1]. Search only returns results above the
// backend threshold, so this is just the number to show, as a percentage.
export function relevance(score: number | null | undefined): string | null {
  return score === null || score === undefined ? null : `${Math.round(score * 100)}%`;
}

// Search shows each document once; this says how many of its passages matched.
export function matchesLabel(matches: number | undefined): string | null {
  return matches && matches > 1 ? `${matches} matching passages` : null;
}

// "Results 11–20 of 37" for one page of search results, plus the page count.
export function pageInfo(
  page: number,
  pageSize: number,
  total: number
): { summary: string; pages: number } {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  if (pages === 1) return { summary: `${total} ${total === 1 ? "result" : "results"}`, pages };
  const first = (page - 1) * pageSize + 1;
  const last = Math.min(page * pageSize, total);
  return { summary: `Results ${first}–${last} of ${total}`, pages };
}

// What an ask/check run is doing right now, in the user's terms. The backend
// only reports a single "thinking" phase, so progress is read from what has
// already streamed in: searches so far, and whether answer text has started.
export function activityMessage(
  phase: string | null,
  searches: number,
  writing: boolean
): string | null {
  if (!phase) return null;
  if (writing) return "Writing the answer…";
  if (searches === 0) return "Planning the first search…";
  return `Searching the corpus, ${searches} ${searches === 1 ? "search" : "searches"} so far…`;
}

export function healthSummary(health: { surrealdb: boolean; llamacpp: boolean }): {
  ok: boolean;
  text: string;
} {
  if (health.surrealdb && health.llamacpp) return { ok: true, text: "Ready" };
  if (!health.surrealdb && !health.llamacpp) return { ok: false, text: "Database and model offline" };
  return { ok: false, text: health.surrealdb ? "Model offline" : "Database offline" };
}

// One line for a finished retrieval trace, e.g. "Searched 5 times, found 9 documents".
export function traceSummary(steps: { query: string; documents: RetrievedDocument[] }[]): string {
  const docs = new Set(steps.flatMap((s) => s.documents.map((d) => d.celex_id))).size;
  const searched = steps.length === 1 ? "Searched once" : `Searched ${steps.length} times`;
  const found = docs === 0 ? "found nothing" : `found ${docs} ${docs === 1 ? "document" : "documents"}`;
  return `${searched}, ${found}`;
}

// EUR-Lex marks an act in force or not; unknown means say nothing rather than guess.
export function actStatus(inForce: boolean | null | undefined): string | null {
  if (inForce === true) return "In force";
  if (inForce === false) return "No longer in force";
  return null;
}

// celex_id -> the first sighting of each act across a run's searches (the
// best-ranked passage's snippet, plus the act's metadata).
export function documentsById(
  steps: { query: string; documents: RetrievedDocument[] }[]
): Map<string, RetrievedDocument> {
  const map = new Map<string, RetrievedDocument>();
  for (const step of steps)
    for (const d of step.documents) if (!map.has(d.celex_id)) map.set(d.celex_id, d);
  return map;
}

// Why a typed year range can't be searched, or null when it can. Inputs are
// the raw field text; empty means "no bound".
export function yearRangeProblem(from: string, to: string): string | null {
  const bad = [from, to].some((y) => y !== "" && !/^\d{4}$/.test(y));
  if (bad) return "Years have four digits, e.g. 1995.";
  if (from && to && Number(from) > Number(to)) return "“From” must not be after “To”.";
  return null;
}

// The API accepts this many earlier turns (backend AskRequest.history); the
// agent itself reads only the last few.
const MAX_HISTORY = 20;

// The earlier turns of an Ask conversation to send with a follow-up: those
// that finished with an answer, oldest first. Unanswered and failed turns add
// nothing the model could use.
export function conversationHistory(
  turns: { question: string; answer: string; error: string | null }[]
): { question: string; answer: string }[] {
  return turns
    .filter((t) => t.answer.trim() !== "" && t.error === null)
    .slice(-MAX_HISTORY)
    .map(({ question, answer }) => ({ question, answer }));
}
