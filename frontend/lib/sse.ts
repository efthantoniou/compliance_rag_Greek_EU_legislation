// One act a search returned. title/date/in_force come from EUR-Lex; acts
// without that metadata (MultiEURLEX rows) leave them empty or null.
export type RetrievedDocument = {
  celex_id: string;
  snippet: string;
  title?: string;
  date?: string | null; // ISO date of the act
  in_force?: boolean | null;
};

export type SseEvent =
  | { type: "status"; data: { phase: string } }
  | { type: "tool"; data: { query: string; documents?: RetrievedDocument[] } }
  | { type: "token"; data: { text: string } }
  | { type: "error"; data: { message: string } }
  | { type: "done"; data: Record<string, never> };

export async function* parseSse(response: Response): AsyncGenerator<SseEvent> {
  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) !== -1) {
      const rawFrame = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);

      let eventType = "message";
      const dataLines: string[] = [];
      for (const line of rawFrame.split("\n")) {
        if (line.startsWith("event:")) eventType = line.slice(6).trim();
        else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
      }
      if (dataLines.length === 0) continue;
      yield { type: eventType, data: JSON.parse(dataLines.join("\n")) } as SseEvent;
    }
  }
}
