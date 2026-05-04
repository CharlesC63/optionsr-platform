import type { SourceAnnotation } from "@/lib/db/queries";

export function SourceBanner({ meta }: { meta: SourceAnnotation }) {
  if (meta.source === "live") {
    return (
      <span className="rounded border border-success/40 bg-success/10 px-1.5 py-0.5 text-xs text-success">
        LIVE
      </span>
    );
  }
  return (
    <span
      className="rounded border border-warning/40 bg-warning/10 px-1.5 py-0.5 text-xs text-warning"
      title={meta.reason ?? "mock data"}
    >
      MOCK{meta.reason ? ` · ${meta.reason}` : ""}
    </span>
  );
}
