import { execFileSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import path from "node:path";

/**
 * Before any test: reset the tests' own hotel ("Juniper House (e2e)", a copy
 * of the demo content) and give its staff login a fresh password.
 *
 * The password is generated here, passed to the seed script in its
 * environment and to the tests in ours, and never printed or written down.
 * The demo hotel itself is never touched, so a run cannot wipe a demo.
 */
export default async function globalSetup() {
  const root = path.resolve(__dirname, "..");
  const compose = process.env.E2E_COMPOSE_FILE || "infra/docker/docker-compose.yml";
  const password = randomBytes(24).toString("base64url");

  const out = execFileSync(
    "docker",
    ["compose", "-f", compose, "exec", "-T", "-e", "E2E_STAFF_PASSWORD",
     "backend", "python", "-m", "app.scripts.seed_e2e"],
    {
      cwd: root,
      env: { ...process.env, E2E_STAFF_PASSWORD: password },
      stdio: ["ignore", "pipe", "inherit"],
      encoding: "utf-8",
    },
  );
  const seeded = JSON.parse(out.trim().split("\n").pop() as string);
  process.env.E2E_HOTEL_ID = String(seeded.hotel_id);
  process.env.E2E_STAFF_EMAIL = seeded.email;
  process.env.E2E_STAFF_PASSWORD = password;
}
