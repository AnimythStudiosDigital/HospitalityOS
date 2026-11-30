"use client";

import { useRouter } from "next/navigation";

import { Button } from "@/components/ui/Button";
import { logout } from "@/lib/auth";
import { useStaffSession } from "@/lib/session";

/** Who is signed in (as the server confirmed it), and the way out. */
export function StaffBar() {
  const router = useRouter();
  const session = useStaffSession();
  const email = session.user?.email ?? "";
  const role = session.role;

  if (!email) return null;
  return (
    <div className="staff-bar">
      {session.hotels.length > 0 && (
        <select
          className="staff-bar-hotel"
          aria-label="Property"
          value={session.hotelId}
          onChange={(e) => session.chooseHotel(Number(e.target.value))}
        >
          {session.hotels.map((h) => (
            <option key={h.id} value={h.id}>
              {h.name}
            </option>
          ))}
        </select>
      )}
      <span className="staff-bar-who">
        {email}
        {role && <span className="staff-bar-role">{role.replace("_", " ")}</span>}
      </span>
      <Button
        type="button"
        variant="link"
        onClick={async () => {
          await logout();
          router.replace("/staff/login");
        }}
      >
        Sign out
      </Button>
    </div>
  );
}
