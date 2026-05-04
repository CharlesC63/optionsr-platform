import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { SourceBanner } from "@/app/_components/SourceBanner";

describe("SourceBanner", () => {
  it("renders LIVE for live source", () => {
    render(<SourceBanner meta={{ source: "live" }} />);
    expect(screen.getByText("LIVE")).toBeInTheDocument();
  });

  it("renders MOCK with reason", () => {
    render(<SourceBanner meta={{ source: "mock", reason: "redis-miss" }} />);
    expect(screen.getByText(/MOCK · redis-miss/)).toBeInTheDocument();
  });

  it("renders MOCK without reason", () => {
    render(<SourceBanner meta={{ source: "mock" }} />);
    expect(screen.getByText("MOCK")).toBeInTheDocument();
  });
});
