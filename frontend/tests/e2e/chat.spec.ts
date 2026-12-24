import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("mw-onboarding-dismissed", "true"));
});

test("sending a question shows it immediately and resolves to a real response", async ({ page }) => {
  // Without an AI key the API can answer before "Thinking..." is ever seen, so the
  // request waits until the test has seen it. The answer itself is the API's own.
  let release = () => {};
  const seen = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/chat", async (route) => {
    if (route.request().method() === "POST") await seen;
    await route.continue();
  });

  await page.goto("/chat");

  const input = page.getByLabel("Chat message");
  await input.fill("Do we have a Klaviyo integration?");
  await input.press("Enter");

  await expect(page.getByText("Do we have a Klaviyo integration?")).toBeVisible();
  // Thinking... while the request is in flight.
  await expect(page.getByRole("button", { name: "Thinking..." })).toBeVisible();
  release();

  // No LLM key is configured for this suite (ci.yml's e2e-smoke job), so the
  // real, deterministic outcome is the agent's own graceful failure path
  // (app/agent/loop.py's run_agent raising, caught by app/chat/page.tsx and
  // rendered inline), not a generated answer -- asserting on that real,
  // reproduced behavior (recovers to a usable state, doesn't hang) is more
  // meaningful here than mocking a fake answer would be.
  await expect(page.getByText("The AI provider needs a correct API key.")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
  // The next question can be typed without clicking the input again.
  await expect(input).toBeFocused();
});

test("the PM/Dev audience toggle switches the selected mode", async ({ page }) => {
  await page.goto("/chat");

  const pmButton = page.getByRole("button", { name: "PM", exact: true });
  // exact: true -- Next.js's own dev-mode-only dev-tools button
  // ("Open Next.js Dev Tools") otherwise substring-matches "Dev" too.
  const devButton = page.getByRole("button", { name: "Dev", exact: true });

  // No aria-pressed/semantic state on this toggle pair -- it's purely a
  // variant="default" (selected, bg-primary) vs variant="outline"
  // (unselected) style distinction (app/chat/page.tsx), so the button's own
  // class is the only real, observable signal of which one is active.
  await expect(devButton).toHaveClass(/bg-primary/);
  await expect(pmButton).not.toHaveClass(/bg-primary/);

  await pmButton.click();

  await expect(pmButton).toHaveClass(/bg-primary/);
  await expect(devButton).not.toHaveClass(/bg-primary/);
});


test("a failed answer isn't sent back with the next question", async ({ page }) => {
  const sent: string[][] = [];
  await page.route("**/chat", async (route) => {
    if (route.request().method() !== "POST") {
      await route.continue();
      return;
    }
    const { messages } = route.request().postDataJSON() as { messages: { content: string }[] };
    sent.push(messages.map((m) => m.content));
    await route.fulfill({
      contentType: "text/event-stream",
      headers: { "Access-Control-Allow-Origin": "*" },
      body: 'event: error\ndata: {"detail": "Provider down."}\n\n',
    });
  });

  await page.goto("/chat");
  for (const [index, question] of ["first", "second"].entries()) {
    await page.getByLabel("Chat message").fill(question);
    await page.getByRole("button", { name: "Send" }).click();
    await expect(page.getByText("Provider down.")).toHaveCount(index + 1);
  }
  expect(sent).toEqual([["first"], ["first", "second"]]);
});
