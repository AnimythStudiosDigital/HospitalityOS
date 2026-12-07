import { expect, test } from "@playwright/test";

import { HOTEL_NAME, ask, openWidget } from "./helpers";

/**
 * The guest's side, on a phone. Each test is a new guest: a fresh browser
 * context, so no conversation carries over.
 *
 * Answers are checked for the facts, not the wording: locally the stack
 * may run a hosted model (which phrases freely, and writes Nepali digits in
 * Devanagari - ७:००), in CI it runs keyless (which quotes the hotel's text).
 * Both must get the facts right.
 */

test("opens with the hotel's own name and says Nepali works", async ({ page }) => {
  await openWidget(page);
  const greeting = page.locator(".bubble-ai").first();
  await expect(greeting).toContainText(HOTEL_NAME);
  await expect(greeting).toContainText("नेपालीमा");
  // Told before typing: an AI, read by staff, and kept.
  await expect(page.locator(".widget-privacy")).toHaveText(
    "You are chatting with an AI. The hotel's staff can read this conversation, and it is saved."
  );
  await expect(page.getByRole("button", { name: "Talk to a person" })).toBeEnabled();
});

test("answers an English question from the hotel's information, with its source", async ({ page }) => {
  await openWidget(page);
  const reply = await ask(page, "What time is breakfast?");
  expect(reply).toMatch(/7(:00)?\s*(AM|am|a\.m\.)/);
  expect(reply).toMatch(/10(:00)?\s*(AM|am|a\.m\.)/);
  await expect(page.locator(".cite").filter({ hasText: "Breakfast" })).toBeVisible();
  await expect(page.locator(".widget-meta")).toContainText("English");
});

test("answers Romanized Nepali", async ({ page }) => {
  await openWidget(page);
  const reply = await ask(page, "breakfast kati baje ho?");
  expect(reply).toMatch(/7|७/);
  expect(reply).toMatch(/10|१०/);
  await expect(page.locator(".widget-meta")).toContainText("Nepali (Romanized)");
  // The way to a person switches language with the guest.
  await expect(page.getByRole("button", { name: "Staff sanga kura garnus" })).toBeVisible();
});

test("answers Devanagari", async ({ page }) => {
  await openWidget(page);
  const reply = await ask(page, "नास्ता कति बजे हो?");
  expect(reply).toMatch(/7|७/);
  expect(reply).toMatch(/10|१०/);
  await expect(page.locator(".widget-meta")).toContainText("नेपाली");
  await expect(page.getByRole("button", { name: "स्टाफसँग कुरा गर्नुहोस्" })).toBeVisible();
});

test("says it does not know rather than inventing an answer", async ({ page }) => {
  await openWidget(page);
  const reply = await ask(page, "Do you have a helipad?");
  expect(reply).toContain("do not want to guess");
  expect(reply).not.toMatch(/\byes\b/i);
});

test("keeps the conversation when the guest reloads the page", async ({ page }) => {
  await openWidget(page);
  await ask(page, "What time is check-in?");
  const number = await page.locator(".widget-meta").innerText();
  await page.reload();
  await expect(page.locator(".bubble-guest")).toHaveText(["What time is check-in?"]);
  await expect(page.locator(".bubble-ai")).toHaveCount(2); // greeting + answer
  await expect(page.locator(".widget-meta")).toContainText(number.split("#")[1]);
});
