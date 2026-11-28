import { Badge } from "@/components/ui/badge";
import { actStatus } from "@/lib/display";

// Whether an act still applies. Deliberately colourless (DESIGN.md: petrol means
// "real source", amber means weak retrieval, nothing else gets colour): a
// repealed act is marked by an outlined, heavier badge, a current one by quiet
// text, and an act of unknown status by nothing at all.
export function ActStatus({ inForce }: { inForce?: boolean | null }) {
  const label = actStatus(inForce);
  if (!label) return null;
  if (inForce === false) {
    return (
      <Badge variant="outline" className="rounded-[3px] font-ui text-xs font-semibold text-foreground">
        {label}
      </Badge>
    );
  }
  return <span className="font-ui text-xs text-muted-foreground">{label}</span>;
}
