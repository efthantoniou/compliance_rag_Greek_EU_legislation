import { describe, expect, it } from "vitest";
import {
  actStatus,
  activityMessage,
  conversationHistory,
  documentsById,
  yearRangeProblem,
  healthSummary,
  matchesLabel,
  pageInfo,
  relevance,
  traceSummary,
} from "./display";

describe("relevance", () => {
  it("is null when there is no cross-encoder score", () => {
    expect(relevance(null)).toBeNull();
    expect(relevance(undefined)).toBeNull();
  });

  it("formats the score as a whole percentage", () => {
    expect(relevance(0.9412)).toBe("94%");
    expect(relevance(0.555)).toBe("56%");
    expect(relevance(1)).toBe("100%");
  });
});

describe("pageInfo", () => {
  it("describes the range shown and the page count", () => {
    expect(pageInfo(2, 10, 37)).toEqual({ summary: "Results 11–20 of 37", pages: 4 });
  });

  it("clips the last page to the total", () => {
    expect(pageInfo(4, 10, 37)).toEqual({ summary: "Results 31–37 of 37", pages: 4 });
  });

  it("reads naturally for a single result", () => {
    expect(pageInfo(1, 10, 1)).toEqual({ summary: "1 result", pages: 1 });
  });

  it("says all results fit when there is one page", () => {
    expect(pageInfo(1, 10, 7)).toEqual({ summary: "7 results", pages: 1 });
  });
});

describe("activityMessage", () => {
  it("is silent when nothing is running", () => {
    expect(activityMessage(null, 0, false)).toBeNull();
  });

  it("says it is planning before the first search", () => {
    expect(activityMessage("thinking", 0, false)).toBe("Planning the first search…");
  });

  it("counts searches while still looking", () => {
    expect(activityMessage("thinking", 1, false)).toBe("Searching the corpus, 1 search so far…");
    expect(activityMessage("thinking", 3, false)).toBe("Searching the corpus, 3 searches so far…");
  });

  it("says it is writing once answer text arrives", () => {
    expect(activityMessage("thinking", 3, true)).toBe("Writing the answer…");
  });
});

describe("healthSummary", () => {
  it("reads as ready when both services are up", () => {
    expect(healthSummary({ surrealdb: true, llamacpp: true })).toEqual({ ok: true, text: "Ready" });
  });

  it("names what is offline", () => {
    expect(healthSummary({ surrealdb: false, llamacpp: true }).text).toBe("Database offline");
    expect(healthSummary({ surrealdb: true, llamacpp: false }).text).toBe("Model offline");
    expect(healthSummary({ surrealdb: false, llamacpp: false }).text).toBe(
      "Database and model offline"
    );
  });
});

describe("traceSummary", () => {
  const doc = (celex_id: string) => ({ celex_id, snippet: "" });

  it("counts searches and distinct documents", () => {
    expect(
      traceSummary([
        { query: "a", documents: [doc("A1"), doc("B2")] },
        { query: "b", documents: [doc("A1"), doc("C3")] },
      ])
    ).toBe("Searched 2 times, found 3 documents");
  });

  it("uses singulars and says when nothing was found", () => {
    expect(traceSummary([{ query: "a", documents: [doc("A1")] }])).toBe(
      "Searched once, found 1 document"
    );
    expect(traceSummary([{ query: "a", documents: [] }])).toBe("Searched once, found nothing");
  });
});

describe("matchesLabel", () => {
  it("says nothing when only the shown passage matched", () => {
    expect(matchesLabel(1)).toBeNull();
    expect(matchesLabel(undefined)).toBeNull();
  });

  it("counts the document's matching passages", () => {
    expect(matchesLabel(3)).toBe("3 matching passages");
  });
});

describe("actStatus", () => {
  it("names a known status and stays silent when it is unknown", () => {
    expect(actStatus(true)).toBe("In force");
    expect(actStatus(false)).toBe("No longer in force");
    expect(actStatus(null)).toBeNull();
    expect(actStatus(undefined)).toBeNull();
  });
});

describe("documentsById", () => {
  it("keeps the first sighting of each act across a run's searches", () => {
    const first = { celex_id: "A1", snippet: "first", title: "Act one", in_force: false };
    const later = { celex_id: "A1", snippet: "later", title: "Act one", in_force: false };
    const other = { celex_id: "B2", snippet: "b" };
    const docs = documentsById([
      { query: "q1", documents: [first] },
      { query: "q2", documents: [later, other] },
    ]);
    expect([...docs.keys()]).toEqual(["A1", "B2"]);
    expect(docs.get("A1")).toBe(first);
  });
});

describe("yearRangeProblem", () => {
  it("accepts an empty, one-sided or ordered range", () => {
    expect(yearRangeProblem("", "")).toBeNull();
    expect(yearRangeProblem("1990", "")).toBeNull();
    expect(yearRangeProblem("1990", "1990")).toBeNull();
  });

  it("explains a reversed or malformed range", () => {
    expect(yearRangeProblem("2010", "2000")).toBe("“From” must not be after “To”.");
    expect(yearRangeProblem("19", "")).toBe("Years have four digits, e.g. 1995.");
  });
});

describe("conversationHistory", () => {
  const turn = (question: string, answer: string, error: string | null = null) => ({
    question,
    answer,
    error,
  });

  it("sends the answered turns, oldest first", () => {
    expect(
      conversationHistory([turn("Q1", "A1"), turn("Q2", ""), turn("Q3", "A3", "failed"), turn("Q4", "A4")])
    ).toEqual([
      { question: "Q1", answer: "A1" },
      { question: "Q4", answer: "A4" },
    ]);
  });

  it("caps the history at the 20 turns the API accepts", () => {
    const turns = Array.from({ length: 25 }, (_, i) => turn(`Q${i}`, `A${i}`));
    const history = conversationHistory(turns);
    expect(history).toHaveLength(20);
    expect(history[0].question).toBe("Q5");
  });
});
