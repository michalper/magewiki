import { expect, test } from "@playwright/test";

/**
 * Real e2e coverage for every remaining check_type that had none before this
 * round: the single-module parser/cache-backed checks (hardcoded_secret,
 * deprecated_annotation, license_risk, magento_php_incompatible), the five
 * real php-analyzer static-analysis tools (phpstan/phpmd/phpcs/rector/
 * phpmetrics), and a real, deliberately failing PHPUnit run
 * (phpunit_failure). Skipped entirely when MAGEWIKI_SCAN_ROOT_2 isn't
 * configured, same pattern as conflicts.spec.ts.
 *
 * Vendor_QualityChecks briefly lived under an "Acme_" namespace: php-
 * analyzer's phpcs --ignore flag is always matched as an unanchored,
 * case-insensitive substring over each file's full absolute path (phpcs's
 * own CLI --ignore= has no "relative" mode), so the bare
 * star-slash-vendor-star-slash pattern matched any ancestor directory
 * merely *named* "Vendor" too --
 * silently excluding every module this project has ever scanned under
 * app/code/Vendor/... from phpcs entirely. Fixed in
 * php-analyzer/public/index.php by anchoring both tools' exclude patterns
 * to the real scanned module path; this module is back to "Vendor_" like
 * its siblings, which now doubles as the regression test for that fix --
 * see the decision log for the full root-cause story.
 */
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("mw-onboarding-dismissed", "true"));
});

async function hasSecondScanRoot(): Promise<boolean> {
  const apiUrl = process.env.PLAYWRIGHT_API_URL ?? "http://localhost:8000";
  const response = await fetch(`${apiUrl}/scan-roots`);
  const { scan_roots: scanRoots } = (await response.json()) as { scan_roots: string[] };
  return scanRoots.length > 1;
}

test("Vendor_QualityChecks shows every single-module check this fixture is designed to trigger", async ({
  page,
}) => {
  test.skip(!(await hasSecondScanRoot()), "MAGEWIKI_SCAN_ROOT_2 not configured for this run");

  await page.goto("/modules");
  await page.getByLabel("Search modules").fill("Vendor_QualityChecks");
  await expect(page.getByText(/^1 of \d+ modules$/)).toBeVisible();

  // Every row renders twice (a `md:hidden` card for small viewports, a real
  // <table> for the rest) -- scoped to the <table> instance, same fix
  // conflicts.spec.ts already needed for the identical reason.
  const table = page.locator("table");
  for (const label of [
    "1 secret", // hardcoded_secret
    "1 deprecated", // deprecated_annotation
    "1 license-risk", // license_risk
    "1 magento-php", // magento_php_incompatible
    "2 phpstan", // phpstan_error
    // 3, not 4: phpmd 3 no longer misreports the read-but-never-assigned
    // $undefinedVariable in Helper/Debug.php as an unused local variable.
    "3 phpmd", // phpmd_issue
    "7 phpcs", // phpcs_violation
    "1 php-compat", // php_compat_issue
    "1 phpmetrics", // phpmetrics_issue
  ]) {
    await expect(table.getByText(label, { exact: true })).toBeVisible();
  }
});

test("a module in the store's vendor/ gets the same PHP checks as one in app/code", async ({ page }) => {
  test.skip(!(await hasSecondScanRoot()), "MAGEWIKI_SCAN_ROOT_2 not configured for this run");

  await page.goto("/modules");
  await page.getByLabel("Search modules").fill("Acme_VendorInstalled");
  await expect(page.getByText(/^1 of \d+ modules$/)).toBeVisible();

  // PHPStan and Rector used to exclude any path containing "vendor", so they
  // reported nothing at all for modules installed by Composer.
  const table = page.locator("table");
  await expect(table.getByText("1 phpstan", { exact: true })).toBeVisible();
  await expect(table.getByText("1 php-compat", { exact: true })).toBeVisible();
  // The module's folder has a comma in its name, which made phpcs skip every file.
  await expect(table.getByText("2 phpcs", { exact: true })).toBeVisible();
  // The library in the module's own vendor/ is not the module's code.
  await expect(table.getByText(/\d+ phpmd/)).toHaveCount(0);
});

test("Vendor_PhpunitSample shows a real failing PHPUnit test", async ({ page }) => {
  test.skip(!(await hasSecondScanRoot()), "MAGEWIKI_SCAN_ROOT_2 not configured for this run");

  await page.goto("/modules");
  await page.getByLabel("Search modules").fill("Vendor_PhpunitSample");
  await expect(page.getByText(/^1 of \d+ modules$/)).toBeVisible();

  const table = page.locator("table");
  await expect(table.getByText("1 test-failure", { exact: true })).toBeVisible();
});

test("a module page says which PHP checks are waiting", async ({ page }) => {
  // The PHP analyzer is up in this run, so its outage is put into the API's
  // real answer instead.
  await page.route(/\/modules\/\d+$/, async (route) => {
    if (route.request().resourceType() === "document") {
      await route.continue();
      return;
    }
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), php_checks_not_run: ["phpstan", "rector"] } });
  });

  await page.goto("/modules");
  await page.getByLabel("Search modules").fill("Vendor_Module");
  await page.getByRole("link", { name: "Vendor_Module", exact: true }).first().click();

  await page.getByText("PHP checks waiting").hover();
  await expect(page.getByText(/Waiting for the next scan: phpstan, rector/).first()).toBeVisible();
});
