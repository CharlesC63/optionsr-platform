import type { PropsWithChildren, ReactNode } from "react";

interface Props {
  title: string;
  right?: ReactNode;
}

export function Card({ title, right, children }: PropsWithChildren<Props>) {
  return (
    <section className="bg-panel border border-line rounded-md">
      <header className="flex items-center justify-between px-4 py-2 border-b border-line text-xs uppercase tracking-wide text-slate-400">
        <span>{title}</span>
        {right}
      </header>
      <div className="p-4">{children}</div>
    </section>
  );
}
