import type { OrderRecord } from "@/lib/live-types";

export const MOCK_OPEN_ORDERS: OrderRecord[] = [
  {
    id: "ord_open_001",
    symbol: "NVDA",
    side: "BUY",
    status: "WORKING",
    contracts: 1,
    limit_price: 24.6,
    filled_price: null,
    submitted_at: "2026-05-03T14:32:14Z",
    updated_at: "2026-05-03T14:32:14Z",
    sleeve_id: "A2",
  },
  {
    id: "ord_open_002",
    symbol: "MU",
    side: "BUY",
    status: "PARTIAL",
    contracts: 4,
    limit_price: 1.9,
    filled_price: 1.9,
    submitted_at: "2026-05-03T14:14:55Z",
    updated_at: "2026-05-03T14:18:40Z",
    sleeve_id: "QB",
  },
];

export const MOCK_RECENT_ORDERS: OrderRecord[] = [
  ...MOCK_OPEN_ORDERS,
  {
    id: "ord_done_001",
    symbol: "QQQ",
    side: "SELL",
    status: "FILLED",
    contracts: 2,
    limit_price: 9.1,
    filled_price: 9.05,
    submitted_at: "2026-05-03T13:30:05Z",
    updated_at: "2026-05-03T13:30:42Z",
    sleeve_id: "B1",
  },
  {
    id: "ord_done_002",
    symbol: "GOOGL",
    side: "BUY",
    status: "CANCELLED",
    contracts: 2,
    limit_price: 3.2,
    filled_price: null,
    submitted_at: "2026-05-03T13:58:30Z",
    updated_at: "2026-05-03T13:59:11Z",
    sleeve_id: "A2",
  },
];
