import { devices, expect, test, type Browser, type Page } from "@playwright/test";

import {
  STAFF_FIRST_NAME,
  ask,
  notes,
  openWidget,
  signIn,
  staffBubbles,
} from "./helpers";

/**
 * The front desk's side, on a laptop, with a guest on a phone where the
 * journey needs one. These are the paths a pilot hotel cannot do without.
 */

async function guestOnPhone(browser: Browser): Promise<Page> {
  const context = await browser.newContext({ ...devices["Pixel 7"] });
  const page = await context.newPage();
  await openWidget(page);
  return page;
}

/** The conversation number the widget shows the guest ("#123"). */
async function conversationNumber(guest: Page): Promise<string> {
  await expect(guest.locator(".widget-meta")).toContainText("#");
  return (await guest.locator(".widget-meta").innerText()).split("#")[1].trim();
}

test("a wrong password is refused, with a message", async ({ page }) => {
  await page.goto("/staff/login");
  await page.getByLabel("Email").fill(process.env.E2E_STAFF_EMAIL as string);
  await page.getByLabel("Password").fill("not-the-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page).toHaveURL(/\/staff\/login/);
});

test("a guest asks for a person; staff take over, reply, hand back and close it", async ({ browser, page }) => {
  // Guest: the button works before they have typed anything.
  const guest = await guestOnPhone(browser);
  await guest.getByRole("button", { name: "Talk to a person" }).click();
  await expect(guest.getByRole("button", { name: "Staff notified" })).toBeDisabled();
  const id = await conversationNumber(guest);

  // Staff: it is at the top of "Needs you", marked as waiting.
  await signIn(page);
  await page.getByRole("tab", { name: /Needs you/ }).click();
  const row = page.locator(".row-card", { hasText: `#${id}` });
  await expect(row).toContainText("waiting for staff");
  await row.click();
  await expect(page.getByRole("heading", { name: new RegExp(`Conversation #${id}`) })).toBeVisible();

  // Take over: the guest is told who joined, by first name.
  await page.getByRole("button", { name: "Take over" }).click();
  await expect(page.getByRole("status")).toContainText("You are handling this conversation");
  await expect(notes(guest).last()).toHaveText(
    `${STAFF_FIRST_NAME} from reception has joined the chat.`
  );

  // Staff reply reaches the guest's phone.
  const hello = "Hello, this is reception. How can I help?";
  await page.getByLabel("Reply to the guest").fill(hello);
  await page.getByLabel("Reply to the guest").press("Enter");
  await expect(page.locator(".msg-staff").last()).toContainText(hello);
  await expect(staffBubbles(guest).last()).toHaveText(hello);

  // While staff handle it, the AI stays silent - and staff see the question.
  const question = "What time is breakfast?";
  expect(await ask(guest, question)).toBeNull();
  await expect(page.locator(".msg-guest").last()).toContainText(question);

  // Hand back: the guest is told, and the AI answers again.
  await page.getByRole("button", { name: "Hand back to AI" }).click();
  await expect(page.getByRole("status")).toContainText("The AI is answering this guest");
  await expect(notes(guest).last()).toHaveText("You are chatting with the AI assistant again.");
  expect(await ask(guest, question)).toMatch(/7|७/);

  // Close it with a reason: it leaves "Needs you" and shows under "Done".
  await page.getByRole("button", { name: "Answered" }).click();
  await expect(page.getByRole("heading", { name: "Closed" })).toBeVisible();
  await page.getByRole("link", { name: "← All conversations" }).click();
  await page.getByRole("tab", { name: /Done/ }).click();
  await expect(page.locator(".row-card", { hasText: `#${id}` })).toContainText("Closed: Answered");
  await page.getByRole("tab", { name: /Needs you/ }).click();
  await expect(page.locator(".row-card", { hasText: `#${id}` })).toHaveCount(0);

  await guest.context().close();
});

test("a booking request in chat arrives on the dashboard as an enquiry", async ({ browser, page }) => {
  const guest = await guestOnPhone(browser);
  const reply = await ask(
    guest,
    "I'd like to book the Garden Double from 20 March to 22 March 2027 for 2 guests."
  );
  expect(reply).toMatch(/noted your request/i);
  const id = await conversationNumber(guest);

  await signIn(page);
  const enquiry = page.locator("tr", { has: page.locator(`a[href="/staff/conversations/${id}"]`) });
  // Not the room preference: keyless extraction does not record it yet
  // (the hosted model does). Dates, nights and guests are rule-based.
  await expect(enquiry.locator("td").nth(3)).toHaveText("2"); // nights
  await expect(enquiry.locator("td").nth(4)).toHaveText("2"); // guests
  await expect(enquiry.getByRole("combobox")).toHaveValue("new");

  await guest.context().close();
});

test("a rate changed in Setup is what the assistant quotes next", async ({ browser, page }) => {
  await signIn(page);
  await page.goto("/setup");
  // Find the Garden Double among the room types, whatever its position.
  const names = page.locator('input[id^="rt-name-"]');
  await expect(names.first()).toBeVisible();
  let index = -1;
  for (let i = 0; i < (await names.count()); i++) {
    if ((await names.nth(i).inputValue()) === "Garden Double") index = i;
  }
  expect(index).toBeGreaterThanOrEqual(0);
  // A figure no other room has: the Garden Twin is 4,200 too, so "the old
  // price is gone" can only be checked against this room's own name.
  await page.locator(`#rt-rate-${index}`).fill("4850");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.locator(".banner-ok")).toContainText("Saved Juniper House (e2e)");

  const guest = await guestOnPhone(browser);
  const reply = await ask(guest, "How much is the Garden Double per night?");
  expect(reply).toMatch(/4,?850/);
  expect(reply).not.toMatch(/Garden Double[^.\n]{0,40}4,?200/);
  await guest.context().close();
});
