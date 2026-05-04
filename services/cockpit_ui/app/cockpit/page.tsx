import { AppHeader } from "@/app/_components/AppHeader";
import { SourceBanner } from "@/app/_components/SourceBanner";
import { getPositions } from "@/lib/db/queries";
import { MOCK_RECOMMENDATIONS } from "@/lib/mock/recommendations";
import { RecommendationFeed } from "./_components/RecommendationFeed";
import { PositionsPanel } from "./_components/PositionsPanel";
import { DiscretionaryBuilder } from "./_components/DiscretionaryBuilder";

export const dynamic = "force-dynamic";

export default async function CockpitPage() {
  // Positions go through the live adapter (live Postgres → fallback
  // mock). Recommendations stay on the mock layer for now — the real
  // recommender is owned by Sleeve B4 (SHAP-driven) and the cockpit
  // is a research+monitoring surface, not a placement surface, per
  // the discretionary-construction discipline.
  const { data: positions, meta } = await getPositions();
  const recs = MOCK_RECOMMENDATIONS;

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
          <div className="mb-2 flex items-center justify-end">
            <SourceBanner meta={meta} />
          </div>
          <PositionsPanel positions={positions} />
        </div>
        <div className="min-h-0 rounded-md border border-border bg-surface p-3 lg:max-h-[calc(100vh-130px)]">
          <DiscretionaryBuilder />
        </div>
      </main>

      <footer className="border-t border-border px-4 py-2 text-xs text-text-faint">
        Cockpit · monitor &amp; research · OptionsR
      </footer>
    </div>
  );
}
