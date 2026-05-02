import type { ReactNode } from "react";

interface Props<T> {
  query: { isLoading: boolean; isError: boolean; error: unknown; data: T | undefined };
  children: (data: T) => ReactNode;
  empty?: ReactNode;
}

export function QueryState<T>({ query, children, empty }: Props<T>) {
  if (query.isLoading) {
    return <div className="text-slate-500 text-sm">loading…</div>;
  }
  if (query.isError) {
    const msg = query.error instanceof Error ? query.error.message : "request failed";
    return <div className="text-crit text-sm">error: {msg}</div>;
  }
  if (!query.data) return <>{empty ?? null}</>;
  return <>{children(query.data)}</>;
}
