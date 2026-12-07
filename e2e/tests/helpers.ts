import { expect, type Page } from "@playwright/test";

export const hotelId = () => Number(process.env.E2E_HOTEL_ID);
export const HOTEL_NAME = "Juniper House (e2e)";
export const STAFF_FIRST_NAME = "Asha";

/** The guest widget, as a link or QR code would open it. */
export async function openWidget(page: Page) {
  await page.goto(`/widget?hotel=${hotelId()}`);
  await expect(page.getByRole("heading", { level: 1 })).toContainText(HOTEL_NAME);
}

export const assistantBubbles = (page: Page) => page.locator(".bubble-ai");
export const staffBubbles = (page: Page) => page.locator(".bubble-staff");
export const notes = (page: Page) => page.locator(".bubble-note");

/**
 * Send a guest message and wait for the turn to finish. Returns the text of
 * the newest assistant bubble, or null if the AI said nothing (a staff
 * member has taken over).
 */
export async function ask(page: Page, text: string): Promise<string | null> {
  const before = await assistantBubbles(page).count();
  const input = page.getByLabel("Your message");
  await input.fill(text);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.locator(".bubble-guest").last()).toHaveText(text);
  // The turn is over when the typing dots go and the input is usable again.
  await expect(page.getByLabel("Assistant is typing")).toHaveCount(0);
  await expect(input).toBeEnabled();
  const after = await assistantBubbles(page).count();
  return after > before ? await assistantBubbles(page).last().innerText() : null;
}

/** Sign in at /staff/login with the tests' own account. */
export async function signIn(page: Page) {
  await page.goto("/staff/login");
  await page.getByLabel("Email").fill(process.env.E2E_STAFF_EMAIL as string);
  await page.getByLabel("Password").fill(process.env.E2E_STAFF_PASSWORD as string);
  await page.getByRole("button", { name: /sign in/i }).click();
  await expect(page.getByRole("heading", { name: "Staff dashboard" })).toBeVisible();
}
