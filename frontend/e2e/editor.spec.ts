import { expect, test } from "@playwright/test";
import {
  E2E_DOC_ID,
  E2E_INITIAL_HEADING,
  E2E_INITIAL_PARAGRAPH,
  E2E_MATTER_ID,
  E2E_PARTNER_EMAIL,
  loginViaUi,
} from "./helpers";

test.describe("Document editor, formatting, save state, and revision history", () => {
  test("renders seeded content, formats text, saves via button and Cmd/Ctrl+S, verifies history and refresh", async ({
    page,
  }) => {
    await loginViaUi(page, E2E_PARTNER_EMAIL);
    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);

    const canvas = page.getByLabel("Document content").first();
    await expect(canvas).toBeVisible();
    await expect(canvas).toContainText(E2E_INITIAL_HEADING);
    await expect(canvas).toContainText(E2E_INITIAL_PARAGRAPH);

    // Wait for initial Saved state before making edits.
    await expect(page.getByText(/^Saved$/).first()).toBeVisible();

    // Edit text and apply bold, italic, heading, bullet list, numbered list via toolbar.
    const toolbar = page.getByRole("toolbar", { name: "Text formatting" });
    await expect(toolbar).toBeVisible();

    await canvas.click();
    await page.keyboard.press("End");
    await page.keyboard.press("Enter");
    const editedPhrase = "E2E added clause text.";
    await page.keyboard.type(editedPhrase);

    // Unsaved state appears after editing.
    await expect(page.getByText(/unsaved/i).first()).toBeVisible();

    // Select typed phrase and apply Bold & Italic.
    await page.keyboard.down("Shift");
    for (let i = 0; i < editedPhrase.length; i++) {
      await page.keyboard.press("ArrowLeft");
    }
    await page.keyboard.up("Shift");
    await toolbar.getByRole("button", { name: "Bold", exact: true }).click();
    await toolbar.getByRole("button", { name: "Italic", exact: true }).click();
    await page.keyboard.press("ArrowRight");

    // Add a heading, bullet item, and numbered item.
    await page.keyboard.press("Enter");
    await toolbar.getByLabel("Paragraph style").selectOption("heading-2");
    await page.keyboard.type("E2E Section Heading");

    await page.keyboard.press("Enter");
    await toolbar.getByRole("button", { name: "Bullet list" }).click();
    await page.keyboard.type("E2E bullet item");

    await page.keyboard.press("Enter");
    await toolbar.getByRole("button", { name: "Bullet list" }).click();
    await toolbar.getByRole("button", { name: "Numbered list" }).click();
    await page.keyboard.type("E2E numbered item");

    // Save via the Change summary input + Save button.
    await page.getByLabel("Change summary").fill("E2E formatting and revision save");
    await page.getByRole("button", { name: /^Save/ }).first().click();

    await expect(page.getByText(/^Saved$/).first()).toBeVisible();

    // Editing after save transitions back to unsaved.
    await canvas.click();
    await page.keyboard.press("End");
    await page.keyboard.type(" Follow-up edit.");
    await expect(page.getByText(/unsaved/i).first()).toBeVisible();

    // Cmd/Ctrl+S shortcut triggers save workflow.
    const modKey = process.platform === "darwin" ? "Meta+s" : "Control+s";
    await page.keyboard.press(modKey);
    await expect(page.getByText(/^Saved$/).first()).toBeVisible();

    // Refresh preserves persisted content.
    await page.reload();
    const reloadedCanvas = page.getByLabel("Document content").first();
    await expect(reloadedCanvas).toContainText(editedPhrase);
    await expect(reloadedCanvas).toContainText("E2E Section Heading");
    await expect(reloadedCanvas).toContainText("E2E bullet item");
    await expect(reloadedCanvas).toContainText("E2E numbered item");
    await expect(reloadedCanvas).toContainText("Follow-up edit.");

    // Revision history displays saved revision summary.
    const docNav = page.getByRole("navigation", { name: "Document views" });
    await docNav.getByRole("button", { name: /history/i }).click();
    await expect(page.getByText("E2E formatting and revision save")).toBeVisible();
  });

  test("unsaved changes prompt on navigation away: cancel preserves, confirm discards", async ({
    page,
  }) => {
    await loginViaUi(page, E2E_PARTNER_EMAIL);
    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);

    const canvas = page.getByLabel("Document content").first();
    await expect(canvas).toBeVisible();
    await expect(page.getByText(/^Saved$/).first()).toBeVisible();

    const tempMarker = "UNSAVED-TEMP-MARKER-7C";
    await canvas.click();
    await page.keyboard.press("End");
    await page.keyboard.type(` ${tempMarker}`);
    await expect(page.getByText(/unsaved/i).first()).toBeVisible();

    // Dismiss (Cancel) the confirmation dialog -> stays on editor and preserves changes.
    page.once("dialog", (dialog) => dialog.dismiss());
    await page.getByRole("link", { name: /back to matter|matter workspace/i }).first().click();
    await expect(page).toHaveURL(new RegExp(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`));
    await expect(canvas).toContainText(tempMarker);

    // Accept (Confirm) the confirmation dialog -> navigates away and discards unsaved edits.
    page.once("dialog", (dialog) => dialog.accept());
    await page.getByRole("link", { name: /back to matter|matter workspace/i }).first().click();
    await expect(page).toHaveURL(new RegExp(`/matters/${E2E_MATTER_ID}(\\?.*)?$`));

    // Reopening document shows only persisted content (tempMarker discarded).
    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);
    const reopenedCanvas = page.getByLabel("Document content").first();
    await expect(reopenedCanvas).toContainText(E2E_INITIAL_HEADING);
    await expect(reopenedCanvas).not.toContainText(tempMarker);
  });

  test("failed save never displays Saved and preserves unsaved content", async ({ page }) => {
    await loginViaUi(page, E2E_PARTNER_EMAIL);
    await page.goto(`/matters/${E2E_MATTER_ID}/editor/${E2E_DOC_ID}`);

    const canvas = page.getByLabel("Document content").first();
    await expect(canvas).toBeVisible();
    await expect(page.getByText(/^Saved$/).first()).toBeVisible();

    const unsavedText = "PRESERVE-ON-FAIL-7C";
    await canvas.click();
    await page.keyboard.press("End");
    await page.keyboard.type(` ${unsavedText}`);
    await expect(page.getByText(/unsaved/i).first()).toBeVisible();

    // Intercept revision save with HTTP 500.
    await page.route(`**/api/v1/editable-documents/${E2E_DOC_ID}/revisions**`, (route) => {
      if (route.request().method() === "POST") {
        return route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({
            error: { code: "internal_error", message: "Simulated save failure." },
          }),
        });
      }
      return route.continue();
    });
    await page.route("**/api/v1/branches/**/revisions**", (route) => {
      if (route.request().method() === "POST") {
        return route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({
            error: { code: "internal_error", message: "Simulated save failure." },
          }),
        });
      }
      return route.continue();
    });

    await page.getByRole("button", { name: /^Save/ }).first().click();

    await expect(page.getByRole("alert").first()).toBeVisible();
    await expect(page.getByText(/^Saved$/)).toHaveCount(0);
    await expect(canvas).toContainText(unsavedText);
  });
});
