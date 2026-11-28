import { useId } from "react";
import { ActStatus } from "@/components/act-status";
import { describeCelex, eurLexUrl } from "@/lib/celex";
import type { RetrievedDocument } from "@/lib/sse";

// The documents an answer actually cites, in the order it first cites them,
// each with its title and whether it is still in force. Appears once, when the
// answer is complete.
export function Sources({
  ids,
  documents,
}: {
  ids: string[];
  documents: Map<string, RetrievedDocument>;
}) {
  // An Ask conversation shows one Sources list per answer, so the heading id
  // must be unique per list.
  const headingId = useId();
  if (ids.length === 0) return null;
  return (
    <section aria-labelledby={headingId} className="motion-settle space-y-3 border-t border-border pt-4">
      <h2 id={headingId} className="field-label">
        Sources
      </h2>
      <ul className="max-w-[66ch] space-y-3">
        {ids.map((id) => {
          const description = describeCelex(id);
          const doc = documents.get(id);
          const snippet = doc?.snippet;
          return (
            <li key={id} className="space-y-0.5">
              <div className="flex flex-wrap items-baseline gap-x-3">
                <a
                  href={eurLexUrl(id)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="font-mono text-sm text-source underline decoration-source/40 underline-offset-4 hover:decoration-source focus-visible:rounded-xs focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:outline-none"
                >
                  {id}
                </a>
                {description && (
                  <span className="font-ui text-[13px] text-muted-foreground">{description}</span>
                )}
                <ActStatus inForce={doc?.in_force} />
              </div>
              {doc?.title && (
                <p className="line-clamp-2 text-[13.5px] leading-[1.55]" title={doc.title}>
                  {doc.title}
                </p>
              )}
              {snippet && (
                <p className="line-clamp-2 text-[13.5px] leading-[1.55] text-muted-foreground">
                  {snippet}
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
