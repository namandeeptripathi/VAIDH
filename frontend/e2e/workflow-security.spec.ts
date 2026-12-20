import { expect, test } from "@playwright/test";
import {
  E2E_DOC_ID,
  E2E_INITIAL_PARAGRAPH,
  E2E_MATTER_ID,
  E2E_OTHER_FIRM_EMAIL,
  E2E_PARTNER_EMAIL,
  E2E_PASSWORD,
  loginViaUi,
} from "./helpers";

test.describe("Workflows, branch isolation, and security boundaries", () => {
  test("creates a branch, isolates edits across branch switch & refresh, opens review & AI drawer", async ({
    page,
  }) => {
    await loginViaUi(page, E2E_PARTNER_EMAIL);
    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);

    const canvas = page.getByLabel("Document content").first();
    await expect(canvas).toBeVisible();
    await expect(page.getByText(/^Saved$/).first()).toBeVisible();

    // Open the Workflows (Branches / Reviews / Merge) drawer.
    await page.getByRole("button", { name: /workflow|branch/i }).first().click();
    const drawer = page.getByRole("dialog");
    await expect(drawer).toBeVisible();

    // Create a new branch unconditionally.
    const branchNameInput = drawer.getByLabel("New branch name");
    await expect(branchNameInput).toBeVisible();
    await branchNameInput.fill("e2e-feature-branch");
    await drawer.getByRole("button", { name: "Create branch" }).click();
    const featureBranchBtn = drawer.getByRole("button", { name: /e2e-feature-branch/ });
    await expect(featureBranchBtn).toBeVisible();
    await featureBranchBtn.click();
    await expect(featureBranchBtn).toHaveAttribute("aria-pressed", "true");
    await drawer.getByRole("button", { name: "Close drawer" }).click();

    // Edit and save branch-specific text on e2e-feature-branch.
    const branchOnlyText = "BRANCH-ISOLATED-CLAUSE-7C";
    await canvas.click();
    await page.keyboard.press("End");
    await page.keyboard.type(` ${branchOnlyText}`);
    await page.getByRole("button", { name: /^Save/ }).first().click();
    await expect(page.getByText(/^Saved$/).first()).toBeVisible();
    await expect(canvas).toContainText(branchOnlyText);

    // Switch back to main and verify main is completely unaffected.
    await page.getByRole("button", { name: /workflow|branch/i }).first().click();
    await expect(drawer).toBeVisible();
    const mainBranchBtn = drawer.getByRole("button", { name: /^main\b/ });
    await mainBranchBtn.click();
    await expect(mainBranchBtn).toHaveAttribute("aria-pressed", "true");
    await drawer.getByRole("button", { name: "Close drawer" }).click();
    await expect(canvas).not.toContainText(branchOnlyText);

    // Reload, switch back to e2e-feature-branch, and confirm persisted isolation.
    await page.reload();
    await expect(canvas).toBeVisible();
    await expect(canvas).not.toContainText(branchOnlyText);

    await page.getByRole("button", { name: /workflow|branch/i }).first().click();
    await expect(drawer).toBeVisible();
    await drawer.getByRole("button", { name: /e2e-feature-branch/ }).click();
    await expect(drawer.getByRole("button", { name: /e2e-feature-branch/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    // Open the Reviews tab inside the existing workflow interface.
    await drawer.getByRole("tab", { name: /review/i }).click();
    await expect(drawer.getByLabel("Review source branch")).toBeVisible();
    await drawer.getByRole("button", { name: "Close drawer" }).click();
    await expect(canvas).toContainText(branchOnlyText);

    // Open and close the AI Assistant panel (no external AI calls).
    const aiBtn = page.getByRole("button", { name: /ai assistant/i }).first();
    await aiBtn.click();
    const aiDrawer = page.getByRole("dialog");
    await expect(aiDrawer).toBeVisible();
    await aiDrawer.getByRole("button", { name: "Close drawer" }).click();
    await expect(aiDrawer).toBeHidden();
  });

  test("unauthorized cross-firm user cannot access another firm's editable document", async ({
    page,
  }) => {
    await loginViaUi(page, E2E_OTHER_FIRM_EMAIL);
    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);

    await expect(page.getByText(E2E_INITIAL_PARAGRAPH)).toHaveCount(0);
    await expect(page.getByRole("alert").or(page.getByText(/not found|unavailable|denied/i)).first()).toBeVisible();
  });

  test("invalid session cookie redirects protected route to /login", async ({ page, context }) => {
    await context.addCookies([
      {
        name: "vaidh_session",
        value: "invalid-tampered-session-token",
        domain: "localhost",
        path: "/",
        httpOnly: true,
        sameSite: "Lax",
      },
    ]);
    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);
    await expect(page).toHaveURL(/\/login$/);
  });

  test("network interruption during save preserves unsaved text and never leaks credentials/plaintext to console or URL", async ({
    page,
  }) => {
    const consoleMessages: string[] = [];
    page.on("console", (msg) => consoleMessages.push(msg.text()));

    await loginViaUi(page, E2E_PARTNER_EMAIL, E2E_PASSWORD);
    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);

    const canvas = page.getByLabel("Document content").first();
    await expect(canvas).toBeVisible();
    await expect(page.getByText(/^Saved$/).first()).toBeVisible();

    const secretMarker = "PRIVATE-DRAFT-CANARY-7C";
    await canvas.click();
    await page.keyboard.press("End");
    await page.keyboard.type(` ${secretMarker}`);

    await page.route("**/revisions**", (route) => {
      if (route.request().method() === "POST") {
        return route.abort("failed");
      }
      return route.continue();
    });

    await page.getByRole("button", { name: /^Save/ }).first().click();

    await expect(page.getByRole("alert").first()).toBeVisible();
    await expect(page.getByText(/^Saved$/)).toHaveCount(0);
    await expect(canvas).toContainText(secretMarker);

    // Ensure no credentials or draft plaintext appear in URL or browser console output.
    expect(page.url()).not.toContain(E2E_PASSWORD);
    expect(page.url()).not.toContain(secretMarker);
    const joinedConsole = consoleMessages.join("\n");
    expect(joinedConsole).not.toContain(E2E_PASSWORD);
    expect(joinedConsole).not.toContain(secretMarker);
  });
});
