import { expect, test } from "@playwright/test";
import {
  E2E_DOC_ID,
  E2E_MATTER_ID,
  E2E_PARTNER_EMAIL,
  E2E_PASSWORD,
  loginViaUi,
} from "./helpers";

test.describe("Authentication and session lifecycle", () => {
  test("unauthenticated access to protected routes redirects to /login", async ({ page }) => {
    await page.goto("/dashboard");
    await expect(page).toHaveURL(/\/login$/);

    await page.goto(`/matters/${E2E_MATTER_ID}`);
    await expect(page).toHaveURL(/\/login$/);

    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);
    await expect(page).toHaveURL(/\/login$/);
  });

  test("invalid credentials display an error alert and keep the user on /login", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Work email").fill(E2E_PARTNER_EMAIL);
    await page.getByLabel("Password", { exact: true }).fill("wrong-password-for-test");
    await page.getByRole("button", { name: "Sign in" }).click();

    const errorAlert = page.getByRole("alert").filter({ hasText: /invalid/i });
    await expect(errorAlert).toBeVisible();
    await expect(errorAlert).toContainText(/invalid/i);
    await expect(page).toHaveURL(/\/login$/);
  });

  test("valid login sets HttpOnly SameSite session cookie, persists on refresh, and logout invalidates it", async ({
    page,
    context,
  }) => {
    await loginViaUi(page, E2E_PARTNER_EMAIL, E2E_PASSWORD);

    // Inspect cookie flags ONLY — never log or print cookie values.
    const cookies = await context.cookies();
    const sessionCookie = cookies.find((c) => c.name === "vaidh_session");
    expect(sessionCookie).toBeDefined();
    expect(sessionCookie?.httpOnly).toBe(true);
    expect(sessionCookie?.sameSite).toBe("Lax");

    // Authenticated route access & refresh persistence.
    await expect(page.getByRole("navigation", { name: "Primary navigation" })).toBeVisible();
    await page.reload();
    await expect(page).toHaveURL(/\/dashboard$/);
    await expect(page.getByRole("navigation", { name: "Primary navigation" })).toBeVisible();

    // Logout invalidates session and blocks protected routes again.
    await page.getByRole("button", { name: /sign out|log out/i }).click();
    await expect(page).toHaveURL(/\/login$/);

    await page.goto("/dashboard");
    await expect(page).toHaveURL(/\/login$/);
  });
});
