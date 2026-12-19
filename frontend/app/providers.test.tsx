import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { makeQueryClient, Providers } from "./providers";

describe("Providers", () => {
  it("renders children wrapped in the query/theme providers", () => {
    render(
      <Providers>
        <div>child content</div>
      </Providers>,
    );
    expect(screen.getByText("child content")).toBeInTheDocument();
  });
});

describe("makeQueryClient", () => {
  it("doesn't treat data as stale right away, so a tab focus doesn't refetch everything", () => {
    expect(makeQueryClient().getDefaultOptions().queries?.staleTime).toBe(30_000);
  });
});
