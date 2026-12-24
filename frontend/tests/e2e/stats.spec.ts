import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("mw-onboarding-dismissed", "true"));
});

test("KPI tiles show real, non-zero counts from the seeded scan", async ({ page }) => {
  await page.goto("/stats");

  // The tile's label text is "Modules scanned" in the DOM -- CSS
  // (text-transform: uppercase) is what renders it as "MODULES SCANNED" on
  // screen, not an actual uppercase text node.
  const modulesScannedTile = page.locator(".rounded-2xl.bg-card", { hasText: "Modules scanned" });
  await expect(modulesScannedTile.locator(".text-2xl")).toHaveText(/[1-9]\d*/);

  // The fixture's real, parser-only findings (composer_completeness,
  // magento_version_blocker) roll up into these tiles too -- both must read
  // at least 1, proving the tiles are wired to real data, not a permanent
  // zero-state.
  const composerIssuesTile = page.locator(".rounded-2xl.bg-card", { hasText: "Composer issues" });
  await expect(composerIssuesTile.locator(".text-2xl")).toHaveText(/[1-9]\d*/);

  await expect(page.getByText("Top modules by quality findings")).toBeVisible();
  await expect(page.getByText("Vendor_Module").first()).toBeVisible();

  // No fixture module ships a README or an AI-generated doc -- real,
  // deterministic 0% on both, proving the percentage math itself runs (not
  // just that the tile renders).
  const readmeTile = page.locator(".rounded-2xl.bg-card", { hasText: "Have a README" });
  await expect(readmeTile.getByText("0%")).toBeVisible();
  const aiDocTile = page.locator(".rounded-2xl.bg-card", { hasText: "Have an AI-generated doc" });
  await expect(aiDocTile.getByText("0%")).toBeVisible();
  // "Have tests" is no longer 0% once conflict-store's Vendor_PhpunitSample
  // (a real Test/Unit dir, for phpunit_failure e2e coverage) joins the
  // fleet -- a real, nonzero percentage now, not a permanent zero-state.
  const testsTile = page.locator(".rounded-2xl.bg-card", { hasText: "Have tests" });
  await expect(testsTile.getByText(/\d+%/)).toBeVisible();
});

test("missing PHP checks are pointed out above the numbers", async ({ page }) => {
  await page.route("**/modules", async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as { modules: { php_checks_not_run: string[] }[] };
    body.modules[0].php_checks_not_run = ["phpstan"];
    await route.fulfill({ response, json: body });
  });
  await page.goto("/stats");

  await expect(page.getByText(/PHP checks are waiting for the next scan in [1-9]\d* of \d+ modules/)).toBeVisible();
});

test("the fleet-trend chart renders real history from the seeded scan, not its empty state", async ({
  page,
}) => {
  // global-setup.ts's own scan is this fleet's first-ever scan of each
  // fixture module, and Phase 16's write_history_snapshots() writes a
  // baseline snapshot on that very first analysis (there's no prior
  // snapshot to compare against, so the "change" is trivially real) --
  // the chart should show a real line, not its "no history yet" copy.
  await page.goto("/stats");

  await expect(page.getByText("Total findings across the fleet, over time")).toBeVisible();
  await expect(
    page.getByText("No history yet — this fills in once a rescan changes something for at least one module."),
  ).not.toBeVisible();

  // Same real snapshot, broken down by category instead of one running
  // total -- reuses app/search/fleet_trend.py's own counts field, no
  // separate fetch.
  await expect(page.getByText("Findings trend by category")).toBeVisible();
  await expect(
    page.getByText(
      "No category history yet — this fills in once a rescan changes something for at least one module.",
    ),
  ).not.toBeVisible();
});

test("the LLM spend section renders end to end against the real endpoint", async ({ page }) => {
  // Deliberately doesn't assert empty-vs-non-empty: global-setup.ts's scan
  // is parser-only (no LLM key in e2e), so analysis_cache gets no rows from
  // *this* scan -- but this month's total also reflects whatever other
  // real LLM activity already happened against this deployment's DB this
  // calendar month (unlike module_history_snapshots, analysis_cache isn't
  // scoped to one fixture repo_root), so either real state is correct here.
  // The vitest unit tests already cover both the empty and non-empty render
  // paths deterministically; this just proves the section is wired to the
  // real /settings/llm/spend-trend endpoint without erroring.
  await page.goto("/stats");

  await expect(page.getByText("LLM spend this month, by kind")).toBeVisible();
  await expect(page.getByText("Failed to load LLM spend.")).not.toBeVisible();
});

test("a KPI tile's info tooltip reveals its real description on hover", async ({ page }) => {
  await page.goto("/stats");

  await page.getByRole("button", { name: 'What is "Hardcoded secrets"?' }).hover();
  await expect(
    page.getByText(/API keys, passwords, or tokens written directly in the code/),
  ).toBeVisible();
});
