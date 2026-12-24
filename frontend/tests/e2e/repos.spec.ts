import { expect, test } from "@playwright/test";

const API_URL = process.env.PLAYWRIGHT_API_URL ?? "http://localhost:8000";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("mw-onboarding-dismissed", "true"));
});

test("the seeded repo shows real stats and a working SBOM download", async ({ page }) => {
  // Scoped to the demo-store repo card specifically -- a second scan root
  // (MAGEWIKI_SCAN_ROOT_2, the conflict-store fixture) may also be
  // configured and shown as its own card, see global-setup.ts.
  const scanRootsResponse = await fetch(`${API_URL}/scan-roots`);
  const { scan_roots: scanRoots } = (await scanRootsResponse.json()) as { scan_roots: string[] };
  const repoRoot = scanRoots[0];

  await page.goto("/repos");
  const repoCard = page.locator(`a[href="/modules?repo=${encodeURIComponent(repoRoot)}"]`);

  await expect(repoCard.getByText("1 module", { exact: true })).toBeVisible();
  await expect(repoCard.getByText("1/1 enabled")).toBeVisible();
  // The fixture module genuinely has no README/tests -- real, deterministic
  // zero counts, not just "the tile renders something".
  await expect(repoCard.getByText("0/1 with README")).toBeVisible();
  await expect(repoCard.getByText("0/1 with tests")).toBeVisible();

  // downloadSbom() (app/repos/page.tsx) uses window.open(url, "_self") --
  // a real navigation, not an <a download> click, but the backend's
  // Content-Disposition: attachment header (GET /repos/sbom) still makes
  // this a real browser download Playwright can observe the same way.
  const downloadPromise = page.waitForEvent("download");
  await repoCard.getByRole("button", { name: "Download SBOM" }).click();
  const download = await downloadPromise;

  expect(download.suggestedFilename()).toMatch(/^sbom-.*\.json$/);
  const path = await download.path();
  expect(path).toBeTruthy();

  // A real, valid CycloneDX document -- not just "a file downloaded",
  // actually the right content.
  const fs = await import("node:fs/promises");
  const sbom = JSON.parse(await fs.readFile(path, "utf-8"));
  expect(sbom.bomFormat).toBe("CycloneDX");
  // Component name is composer_name when present (build_cyclonedx_sbom()'s
  // own bom_ref rule), not the module's own display name.
  expect(sbom.components.some((c: { name: string }) => c.name === "vendor/module-sample")).toBe(true);
});

test("clicking a repo card navigates to a repo-filtered Modules view", async ({ page }) => {
  const scanRootsResponse = await fetch(`${API_URL}/scan-roots`);
  const { scan_roots: scanRoots } = (await scanRootsResponse.json()) as { scan_roots: string[] };
  const repoRoot = scanRoots[0];

  await page.goto("/repos");
  // The whole card is a real <Link href="/modules?repo=..."> (app/repos/
  // page.tsx) -- "Download SBOM" is a nested <button> with its own
  // stopPropagation so it doesn't trigger this same navigation, but the
  // card-level link itself was never exercised. Matched by its real href
  // rather than its accessible name, which would otherwise be the whole
  // card's concatenated text (module count, enabled/README/tests stats,
  // quality badges, and the nested Download SBOM button).
  await page.locator(`a[href="/modules?repo=${encodeURIComponent(repoRoot)}"]`).click();

  await expect(page).toHaveURL(`/modules?repo=${encodeURIComponent(repoRoot)}`);
  // Scoped to the "Filtering by repo:" banner specifically -- the same
  // repoRoot text also legitimately appears elsewhere on this page (the
  // "Scannable under:" scan-form helper text), so a bare page-wide match is
  // ambiguous.
  const filterBanner = page.locator("div", { hasText: "Filtering by repo:" }).last();
  await expect(filterBanner.getByText(repoRoot, { exact: true })).toBeVisible();
  // "1 of N modules" -- the repo filter narrows the visible rows to 1, but
  // the denominator is the *unfiltered* total across every repo (see
  // app/modules/page.tsx), which is no longer exactly 1 once a second scan
  // root (MAGEWIKI_SCAN_ROOT_2) is also configured.
  await expect(page.getByText(/^1 of \d+ modules$/)).toBeVisible();
});

test("the duplicate-modules table is omitted when no module has been embedded", async ({ page }) => {
  // No e2e fixture ever gets a real LLM/embedding key (same constraint
  // module-detail.spec.ts's "Similar modules" empty-state assertion
  // already documents) -- nothing in the whole fleet has a 'module' chunk,
  // so find_duplicate_module_pairs always returns [] here. The ranking
  // logic itself is fully covered at the pytest layer instead.
  await page.goto("/repos");
  await expect(page.getByRole("heading", { name: "Repos" })).toBeVisible();
  await expect(page.getByText("Possible duplicate modules")).not.toBeVisible();
});

test("the pages with a store's path and actions don't scroll sideways on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  for (const [path, loaded] of [
    ["/repos", "Check upgrade impact"],
    ["/modules", /Scannable under/],
  ] as const) {
    await page.goto(path);
    await expect(page.getByText(loaded).first()).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  }
});

test("a store whose folder is gone can be removed", async ({ page }) => {
  // The answers are made up: the other tests need the real stores.
  const gone = {
    repo_root: "/sites/gone",
    folder_missing: true,
    module_count: 2,
    enabled_count: 2,
    has_readme_count: 0,
    has_tests_count: 0,
    finding_counts: {},
    last_scanned_at: "2026-01-01T00:00:00Z",
  };
  let removed = false;
  await page.route(/\/repos(\?repo_root=.*)?$/, async (route) => {
    if (route.request().resourceType() === "document") return route.fallback();
    if (route.request().method() === "DELETE") {
      expect(new URL(route.request().url()).searchParams.get("repo_root")).toBe("/sites/gone");
      removed = true;
      return route.fulfill({ json: { modules_removed: 2 } });
    }
    return route.fulfill({ json: removed ? [] : [gone] });
  });

  await page.goto("/repos");
  await expect(page.getByText("Folder not found")).toBeVisible();
  await page.getByRole("button", { name: "Remove" }).click();
  await expect(page).toHaveURL("/repos"); // the button lies on a card that is a link
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("/sites/gone")).toBeVisible();
  await dialog.getByRole("button", { name: "Remove" }).click();

  await expect(page.getByText("No repos scanned yet.")).toBeVisible();
  await expect(dialog).not.toBeVisible();
});


test("the tables of shared and duplicate modules don't widen the page on a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  const name = "Vendor_InventoryConfigurableProductAdminUi";
  const stores = ["/var/www/html/production", "/var/www/html/staging"].map((repo_root) => ({ repo_root, setup_version: "1.0" }));
  await page.route("**/modules/overlap", (route) =>
    route.fulfill({
      headers: { "Access-Control-Allow-Origin": "*" },
      json: [{ name, store_count: 2, version_drift: false, stores }],
    }),
  );
  await page.route("**/modules/duplicate-pairs", (route) =>
    route.fulfill({
      headers: { "Access-Control-Allow-Origin": "*" },
      json: [{ module_a_id: 1, module_b_id: 2, module_a_name: name, module_b_name: `${name}Copy`, similarity: 0.95 }],
    }),
  );

  await page.goto("/repos");
  await expect(page.getByText(`${name}Copy`)).toBeAttached();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});
