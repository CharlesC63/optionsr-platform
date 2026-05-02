import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  CockpitConfig,
} from "@/lib/auth";
import type {
  HealthSummary,
  HypothesisRun,
  Order,
  Overview,
  Position,
  ResearchArtifact,
  Sleeve,
  SleeveDetail,
} from "@/lib/types";

export const useConfig = () =>
  useQuery({
    queryKey: ["config"],
    queryFn: () => api<CockpitConfig>("/api/config"),
    staleTime: Infinity,
  });

export const useOverview = () =>
  useQuery({
    queryKey: ["overview"],
    queryFn: () => api<Overview>("/api/overview"),
    refetchInterval: 30_000,
  });

export const usePositions = () =>
  useQuery({
    queryKey: ["positions"],
    queryFn: () => api<Position[]>("/api/positions"),
    refetchInterval: 30_000,
  });

export const useOrders = () =>
  useQuery({
    queryKey: ["orders"],
    queryFn: () => api<Order[]>("/api/orders?limit=200"),
    refetchInterval: 60_000,
  });

export const useSleeves = () =>
  useQuery({
    queryKey: ["sleeves"],
    queryFn: () => api<Sleeve[]>("/api/sleeves"),
    refetchInterval: 60_000,
  });

export const useSleeveDetail = (id: string) =>
  useQuery({
    queryKey: ["sleeves", id],
    queryFn: () => api<SleeveDetail>(`/api/sleeves/${id}`),
    enabled: Boolean(id),
  });

export const useHypothesisRuns = () =>
  useQuery({
    queryKey: ["hypothesis"],
    queryFn: () => api<HypothesisRun[]>("/api/hypothesis"),
    refetchInterval: 120_000,
  });

export const useHealth = () =>
  useQuery({
    queryKey: ["health"],
    queryFn: () => api<HealthSummary>("/api/health/system"),
    refetchInterval: 30_000,
  });

export const useResearch = (prefix = "") =>
  useQuery({
    queryKey: ["research", prefix],
    queryFn: () => api<ResearchArtifact[]>(`/api/research?prefix=${encodeURIComponent(prefix)}`),
  });
