import { test, expect, type Page } from "@playwright/test";

const BASE = process.env.PLAYWRIGHT_BASE_URL || "http://localhost:3000";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

async function offline(page: Page) {
  // Never call a deployed API or send analytics from a regression fixture.
  await page.route("**/*", (route) => {
    const url = new URL(route.request().url());
    if (url.origin === new URL(BASE).origin) return route.continue();
    return route.abort();
  });
}

for (const theme of ["dark", "light"] as const) {
  for (const mobile of [false, true]) {
    test(`home navigation from changelog in ${theme} on ${mobile ? "mobile" : "desktop"}`, async ({ page }) => {
      await offline(page);
      if (mobile) await page.setViewportSize({ width: 390, height: 844 });
      await page.addInitScript((value) => localStorage.setItem("miryn-theme", value), theme);
      await page.goto(`${BASE}/changelog`);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      const date = page.locator("p[class*=date]").first();
      await expect(date).toBeVisible();
      const contrast = await date.evaluate((el) => {
        const luminance = (color: string) => color.match(/\d+/g)!.slice(0,3).map(Number).map((v) => v / 255).map((v) => v <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4).reduce((sum, v, i) => sum + v * [.2126,.7152,.0722][i], 0);
        const text = luminance(getComputedStyle(el).color);
        let bg = el as Element | null;
        while (bg && getComputedStyle(bg).backgroundColor === "rgba(0, 0, 0, 0)") bg = bg.parentElement;
        const background = luminance(getComputedStyle(bg!).backgroundColor);
        return (Math.max(text, background) + .05) / (Math.min(text, background) + .05);
      });
      expect(contrast).toBeGreaterThanOrEqual(4.5);
      if (mobile) await page.getByRole("button", { name: "Open navigation" }).click();
      await page.getByRole("link", { name: "Features", exact: true }).click();
      await expect(page).toHaveURL(`${BASE}/#features`);
      await expect(page.locator("#features")).toBeVisible();
      await expect.poll(() => page.locator("#features").evaluate((node) => {
        const box = node.getBoundingClientRect();
        return box.top < window.innerHeight && box.bottom > 0;
      })).toBe(true);
    });
  }
}

test("retains last-loaded chats and disables mutations during a retryable failure", async ({ page }) => {
  await offline(page);
  await page.addInitScript(() => localStorage.setItem("miryn_token", "fixture-token"));
  await page.route(`${API}/auth/me`, (route) => route.fulfill({ json: { id: "test", email: "test@example.invalid", full_name: "Fixture" } }));
  let unavailable = false;
  await page.route(`${API}/chat/conversations`, (route) => unavailable
    ? route.fulfill({ status: 429, headers: { "Retry-After": "3", "Access-Control-Expose-Headers": "Retry-After" }, json: { detail: "test limit" } })
    : route.fulfill({ json: [{ id: "c1", title: "Fixture chat", updated_at: new Date().toISOString(), is_pinned: false }] }));
  await page.route(`${API}/chat/history?**`, (route) => route.fulfill({ json: [] }));
  await page.route(`${API}/memory/`, (route) => route.fulfill({ json: { facts: [], emotions: [], recent: [] } }));
  await page.goto(`${BASE}/chat`);
  await expect(page.getByRole("link", { name: "Fixture chat" })).toBeVisible();
  unavailable = true;
  await page.getByRole("link", { name: "Memory", exact: true }).click();
  await expect(page.getByText("Showing the last loaded chats. They may be out of date.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Fixture chat" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Clear all" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Wait before retrying" })).toBeDisabled();
  unavailable = false;
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.getByText("Showing the last loaded chats. They may be out of date.")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Clear all" })).toBeEnabled();
});

test("memory page retains the other last-loaded memories if refresh after deletion fails", async ({ page }) => {
  await offline(page);
  await page.addInitScript(() => localStorage.setItem("miryn_token", "fixture-token"));
  await page.route(`${API}/auth/me`, (route) => route.fulfill({ json: { id: "test", email: "test@example.invalid", full_name: "Fixture" } }));
  await page.route(`${API}/chat/conversations`, (route) => route.fulfill({ json: [] }));
  let deleted = false;
  const fact = (id: string, content: string) => ({ id, content, memory_tier: "core", created_at: new Date().toISOString() });
  await page.route(`${API}/memory/`, (route) => deleted
    ? route.fulfill({ status: 503, json: { detail: "unavailable" } })
    : route.fulfill({ json: { facts: [fact("a","Keep me"), fact("b","Remove me")], emotions: [], recent: [] } }));
  await page.route(`${API}/memory/b`, (route) => { deleted = true; return route.fulfill({ status: 204 }); });
  await page.goto(`${BASE}/memory`);
  await expect(page.getByText("Remove me")).toBeVisible();
  await page.locator("li").filter({ hasText: "Remove me" }).getByRole("button", { name: "Delete memory" }).click();
  await expect(page.getByText("Showing the last loaded memories. They may be out of date.")).toBeVisible();
  await expect(page.getByText("Remove me")).toHaveCount(0);
  await expect(page.getByText("Keep me")).toBeVisible();
  await expect(page.getByRole("button", { name: "Delete memory" })).toBeDisabled();
});
