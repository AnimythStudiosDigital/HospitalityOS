/**
 * The public front page: what Guestfold is, and the way in for staff.
 *
 * It used to be a developer health check ("Platform foundation - Stage 2
 * bootstrap", API status lines). Health has its own endpoint, /health,
 * and a hotel owner opening the site should not be reading build stages.
 */
export default function Home() {
  return (
    <main className="shell landing">
      <h1 className="page-title">Guestfold</h1>
      <p className="page-sub">
        An AI receptionist for independent hotels: it answers guests from your
        own information, in English and Nepali, and hands over to your staff
        when it should.
      </p>
      <p>
        <a className="btn btn-primary" href="/staff/login">
          Staff sign-in
        </a>
      </p>
    </main>
  );
}
