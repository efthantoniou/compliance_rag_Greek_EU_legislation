"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Markdown from "react-markdown";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Composer } from "@/components/composer";
import { RetrievalTrace, type TraceStep } from "@/components/retrieval-trace";
import { Sources } from "@/components/sources";
import { citedCelexIds, linkifyCelexCitations } from "@/lib/celex";
import { conversationHistory, documentsById } from "@/lib/display";
import { parseSse } from "@/lib/sse";
import { ExternalLink, SnippetContext } from "@/components/external-link";
import { AskEmpty } from "@/components/empty-state";

// One exchange of the conversation: the question, the searches the agent ran
// for it, and the answer built from them.
type Turn = {
  question: string;
  searches: TraceStep[];
  answer: string;
  error: string | null;
};

export default function AskView() {
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  // Progress of the turn being answered (always the last one) while busy.
  const [phase, setPhase] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  // Abort any in-flight stream if the component unmounts (panels stay mounted
  // across mode switches, so this is leaving the page).
  useEffect(() => () => abortRef.current?.abort(), []);

  const canAsk = question.trim().length > 0 && !busy;
  const followUp = turns.length > 0;

  // Apply a change to the turn being answered.
  function updateLast(change: (t: Turn) => Turn) {
    setTurns((ts) => ts.map((t, i) => (i === ts.length - 1 ? change(t) : t)));
  }

  async function ask() {
    if (!canAsk) return;
    const asked = question.trim();
    // Earlier turns go with the question so a follow-up ("and for buses?")
    // can be understood. The conversation lives here; the server keeps none.
    const history = conversationHistory(turns);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setBusy(true);
    setPhase("thinking");
    setQuestion("");
    setTurns((ts) => [...ts, { question: asked, searches: [], answer: "", error: null }]);
    try {
      const res = await fetch("/api/ask", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ question: asked, history }),
        signal: controller.signal,
      });
      if (!res.ok || !res.body) throw new Error(`Request failed (${res.status})`);
      for await (const event of parseSse(res)) {
        if (event.type === "status") setPhase(event.data.phase);
        else if (event.type === "tool")
          updateLast((t) => ({
            ...t,
            searches: [
              ...t.searches,
              { query: event.data.query, documents: event.data.documents ?? [] },
            ],
          }));
        else if (event.type === "token")
          updateLast((t) => ({ ...t, answer: t.answer + event.data.text }));
        else if (event.type === "error") updateLast((t) => ({ ...t, error: event.data.message }));
        else if (event.type === "done") setPhase(null);
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") return;
      updateLast((t) => ({ ...t, error: e instanceof Error ? e.message : "Request failed" }));
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setBusy(false);
        setPhase(null);
      }
    }
  }

  function newConversation() {
    abortRef.current?.abort();
    abortRef.current = null;
    setBusy(false);
    setPhase(null);
    setTurns([]);
  }

  const composer = (
    <Composer>
      <div className="space-y-1.5">
        <label htmlFor="ask-question" className="field-label">
          {followUp ? "Follow-up question" : "Your question"}
        </label>
        <Textarea
          id="ask-question"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder={
            followUp
              ? "Ask a follow-up, e.g. “and for buses?” or “is it still in force?”"
              : "Ask a question about Greek / EU legislation…"
          }
          rows={3}
        />
      </div>
      <div className="flex flex-wrap gap-2">
        <Button onClick={ask} disabled={!canAsk} className="min-h-11">
          {busy ? "Asking…" : "Ask"}
        </Button>
        {followUp && (
          <Button variant="outline" onClick={newConversation} className="min-h-11 font-ui">
            New conversation
          </Button>
        )}
      </div>
    </Composer>
  );

  if (!followUp) {
    return (
      <div className="space-y-5">
        {composer}
        <AskEmpty />
      </div>
    );
  }

  // A conversation reads top to bottom, so the input follows the latest answer.
  return (
    <div className="space-y-5">
      {turns.map((turn, i) => {
        const current = i === turns.length - 1;
        return (
          <AskTurn
            key={i}
            turn={turn}
            first={i === 0}
            phase={current ? phase : null}
            answering={current && busy}
          />
        );
      })}
      {composer}
    </div>
  );
}

function AskTurn({
  turn,
  first,
  phase,
  answering,
}: {
  turn: Turn;
  first: boolean;
  phase: string | null;
  answering: boolean;
}) {
  // celex_id -> first sighting of each act across this turn's searches (its
  // snippet for citation previews, its title and status for Sources).
  const documents = useMemo(() => documentsById(turn.searches), [turn.searches]);
  const snippets = useMemo(
    () => new Map([...documents].map(([id, d]) => [id, d.snippet])),
    [documents]
  );

  return (
    <section
      aria-label={`Question: ${turn.question}`}
      className={first ? "space-y-4" : "space-y-4 border-t border-border pt-5"}
    >
      <div className="space-y-1">
        <p className="field-label">{first ? "You asked" : "Follow-up"}</p>
        <p className="max-w-[66ch] text-[16px] leading-[1.6] whitespace-pre-wrap">
          {turn.question}
        </p>
      </div>
      <RetrievalTrace steps={turn.searches} phase={phase} writing={turn.answer.length > 0} />
      {turn.error && (
        <p role="alert" className="text-sm text-destructive">
          {turn.error}
        </p>
      )}
      {turn.answer && (
        <div className="prose prose-sm max-w-[66ch] dark:prose-invert">
          <SnippetContext.Provider value={snippets}>
            <Markdown components={{ a: ExternalLink }}>{linkifyCelexCitations(turn.answer)}</Markdown>
          </SnippetContext.Provider>
        </div>
      )}
      {!answering && turn.answer && (
        <Sources ids={citedCelexIds(turn.answer)} documents={documents} />
      )}
    </section>
  );
}
