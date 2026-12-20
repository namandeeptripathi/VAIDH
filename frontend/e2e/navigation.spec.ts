import { expect, test } from "@playwright/test";
import {
  E2E_DOC_ID,
  E2E_DOC_TITLE,
  E2E_MATTER_ID,
  E2E_PARTNER_EMAIL,
  loginViaUi,
} from "./helpers";

test.describe("Three-context workspace navigation", () => {
  test("navigates Dashboard -> Matters -> Matter -> Editor -> Matter with Back/Forward and refresh", async ({
    page,
  }) => {
    await loginViaUi(page, E2E_PARTNER_EMAIL);

    // Context 1: Dashboard -> Matters
    const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
    await expect(primaryNav).toBeVisible();
    await expect(primaryNav.getByRole("link", { name: /dashboard/i })).toHaveAttribute(
      "aria-current",
      "page",
    );

    await primaryNav.getByRole("link", { name: /matters/i }).click();
    await expect(page).toHaveURL(/\/matters$/);
    await expect(primaryNav.getByRole("link", { name: /matters/i })).toHaveAttribute(
      "aria-current",
      "page",
    );

    // Context 2: Open Matter
    await page.getByRole("link", { name: /sahyadri acquisition/i }).first().click();
    await expect(page).toHaveURL(new RegExp(`/matters/${E2E_MATTER_ID}`));
    const matterNav = page.getByRole("navigation", { name: "Matter sections" });
    await expect(matterNav).toBeVisible();

    // Context 3: Open Editable Document directly & verify document context nav
    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);
    await expect(page).toHaveURL(new RegExp(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}$`));
    const docNav = page.getByRole("navigation", { name: "Document views" });
    await expect(docNav).toBeVisible();
    await expect(page.getByText(E2E_DOC_TITLE).first()).toBeVisible();

    // Switch document view to History and verify URL sync + Back/Forward
    await docNav.getByRole("button", { name: /history/i }).click();
    await expect(page).toHaveURL(/view=history/);

    await page.goBack();
    await expect(page).not.toHaveURL(/view=history/);

    await page.goForward();
    await expect(page).toHaveURL(/view=history/);

    // Direct URL refresh preserves document context view
    await page.reload();
    await expect(page).toHaveURL(/view=history/);
    await expect(page.getByRole("navigation", { name: "Document views" })).toBeVisible();

    // Return to Matter Workspace
    await page.getByRole("link", { name: /back to matter|matter workspace/i }).first().click();
    await expect(page).toHaveURL(new RegExp(`/matters/${E2E_MATTER_ID}`));
    await expect(page.getByRole("navigation", { name: "Matter sections" })).toBeVisible();
  });
});
