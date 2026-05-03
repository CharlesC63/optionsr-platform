import { AppHeader } from "@/app/_components/AppHeader";
import { getMockReplayDataset } from "@/lib/mock/replay";
import { ReplayShell } from "./_components/ReplayShell";

export const dynamic = "force-dynamic";

export default function ReplayPage() {
  // Phase 1: load the mock dataset directly server-side.
  // Phase 2: switch to fetch('/api/replay?symbol=…&timeframe=…') against
  // a backend that reads experiments/sleeve_a/replays/*.parquet.
  const data = getMockReplayDataset();
  return (
    <div className="flex min-h-screen flex-col bg-background">
      <AppHeader active="replay" />
      <main className="flex-1">
        <ReplayShell data={data} />
      </main>
    </div>
  );
}
