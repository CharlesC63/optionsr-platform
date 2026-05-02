import { Navigate, Route, Routes } from "react-router-dom";
import { Layout } from "@/components/Layout";
import { OverviewView } from "@/views/Overview";
import { PositionsView } from "@/views/Positions";
import { OrdersView } from "@/views/Orders";
import { SleevesIndexView } from "@/views/SleevesIndex";
import { SleeveDetailView } from "@/views/SleeveDetail";
import { HypothesisView } from "@/views/Hypothesis";
import { HealthView } from "@/views/Health";
import { ResearchView } from "@/views/Research";
import { SignInView } from "@/views/SignIn";

export function App() {
  return (
    <Routes>
      <Route path="/signin" element={<SignInView />} />
      <Route path="/auth/callback" element={<SignInView />} />
      <Route element={<Layout />}>
        <Route index element={<OverviewView />} />
        <Route path="positions" element={<PositionsView />} />
        <Route path="orders" element={<OrdersView />} />
        <Route path="sleeves" element={<SleevesIndexView />} />
        <Route path="sleeves/:id" element={<SleeveDetailView />} />
        <Route path="hypothesis" element={<HypothesisView />} />
        <Route path="health" element={<HealthView />} />
        <Route path="research" element={<ResearchView />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
