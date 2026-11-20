import { cn } from "@/lib/util";

export function Orb({ size = 28, busy = false, className }: { size?: number; busy?: boolean; className?: string }) {
  return <span aria-hidden className={cn("orb inline-block shrink-0", className)} data-busy={busy} style={{ width: size, height: size }} />;
}
