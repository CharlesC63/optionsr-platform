import { MOCK_RECOMMENDATIONS } from "@/lib/mock/recommendations";
import { MOCK_POSITIONS } from "@/lib/mock/positions";
import { AppHeader } from "@/app/_components/AppHeader";
import { RecommendationFeed } from "./_components/RecommendationFeed";
import { PositionsPanel } from "./_components/PositionsPanel";
import { DiscretionaryBuilder } from "./_components/DiscretionaryBuilder";

export const dynamic = "force-dynamic";

export default function CockpitPage() {
  // Phase 1: read from the mock layer directly (server component).
  // Phase 2 will swap to fetch('/api/...') against the real engine.
  const recs = MOCK_RECOMMENDATIONS;
  const positions = MOCK_POSITIONS;

  return (
    <div className="flex min-h-screen flex-col bg-background">
      <AppHeader active="cockpit" />

      <main
        className="grid flex-1 gap-3 p-3 lg:grid-cols-[minmax(0,2fr)_minmax(0,1.2fr)_minmax(0,1.2fr)]"
        aria-label="Trading cockpit — three-column layout"
      >
        <div className="min-h-0 rounded-md border border-border bg-surface p-3 lg:max-h-[calc(100vh-130px)]">
          <RecommendationFeed recs={recs} />
        </div>
        <div className="min-h-0 rounded-md border border-border bg-surface p-3 lg:max-h-[calc(100vh-130px)]">
          <PositionsPanel positions={positions} />
        </div>
        <div className="min-h-0 rounded-md border border-border bg-surface p-3 lg:max-h-[calc(100vh-130px)]">
          <DiscretionaryBuilder />
        </div>
      </main>

      <footer className="border-t border-border px-4 py-2 text-xs text-text-faint">
        Phase 1 cockpit · mocked data layer · OptionsR
      </footer>
    </div>
  );
}
