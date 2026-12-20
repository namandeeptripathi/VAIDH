import { expect, type Page } from "@playwright/test";

export const E2E_MATTER_ID = "A-ACQ-001";
export const E2E_OTHER_FIRM_MATTER_ID = "B-MATTER-001";
export const E2E_DOC_ID = "E2E-DOC-001";
export const E2E_DOC_TITLE = "E2E Master Services Agreement";
export const E2E_INITIAL_HEADING = "Initial E2E Agreement Heading";
export const E2E_INITIAL_PARAGRAPH =
  "Original confidentiality clause text for automated verification.";

export const E2E_PARTNER_EMAIL = "maya@mehtarao.example";
export const E2E_OTHER_FIRM_EMAIL = "leena@iyermenon.example";
export const E2E_PASSWORD =
  process.env.VAIDH_E2E_PASSWORD ?? "vaidh-local-demo-pass";

export async function loginViaUi(page: Page, email: string, password = E2E_PASSWORD) {
  await page.goto("/login");
  await page.getByLabel("Work email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/dashboard$/);
}
