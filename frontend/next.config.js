/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,

  // Traces the minimal set of files the server actually needs into
  // .next/standalone, so the production image ships ~200MB of node_modules
  // less. Ignored by `next dev`, so local development is unaffected.
  output: "standalone",

  // The API is served from the same origin in production (Traefik routes
  // /api to the backend), which is what makes the session cookie
  // same-origin there. NEXT_PUBLIC_API_URL is left empty in prod so fetch
  // uses relative paths.
  poweredByHeader: false,

  // Inlined into the middleware bundle at build time: where middleware
  // reaches the backend inside the deployment network. Server-only, and
  // only referenced by middleware.ts, so it never reaches the browser.
  env: { INTERNAL_API_URL: process.env.INTERNAL_API_URL || "" },

  // Who may put our pages in an iframe.
  //
  // Everything defaults to NOBODY: the staff dashboard and /setup inside
  // someone else's frame is a clickjacking target. The one exception is the
  // guest widget, which exists to be framed by hotels' own websites via
  // public/embed.js. Its frame-ancestors is set per hotel by middleware.ts
  // from the hotel's own allowlist - NOT here, because browsers enforce
  // every CSP header they receive and a static one would combine with it.
  //
  // Set here AND mirrored in Traefik (infra/docker/docker-compose.prod.yml),
  // because Traefik's DENY would otherwise be added on top in production.
  async headers() {
    return [
      {
        // Every path except /widget. A negative match rather than a later
        // override, because a later rule can replace a header's value but
        // cannot remove it, and any X-Frame-Options at all blocks framing.
        source: "/:path((?!widget$).*)",
        headers: [
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
        ],
      },
      {
        // Short cache: a fix to the loader should reach every hotel's site
        // within minutes, not whenever their visitors' caches expire.
        source: "/embed.js",
        headers: [{ key: "Cache-Control", value: "public, max-age=300" }],
      },
    ];
  },
};

module.exports = nextConfig;
