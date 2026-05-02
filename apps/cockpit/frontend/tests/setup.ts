import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";
import { cleanup } from "@testing-library/react";

class FakeResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}
// jsdom does not implement ResizeObserver — recharts ResponsiveContainer needs it.
(globalThis as { ResizeObserver?: unknown }).ResizeObserver = FakeResizeObserver;

afterEach(() => cleanup());
