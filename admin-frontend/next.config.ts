import type { NextConfig } from "next";

const apiOrigin =
  process.env.API_PROXY_TARGET || process.env.NEXT_PUBLIC_API_ORIGIN || "http://127.0.0.1:8000";

const isDev = process.env.NODE_ENV !== "production";
const cspDirectives = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  "connect-src 'self'",
  "frame-src 'none'",
  "frame-ancestors 'none'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
].join("; ");

const nextConfig: NextConfig = {
  reactStrictMode: true,
  devIndicators: false,
  images: {
    unoptimized: true,
  },
  poweredByHeader: false,
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Robots-Tag", value: "noindex, nofollow, noarchive" },
          { key: "Cache-Control", value: "no-store" },
          { key: "Content-Security-Policy", value: cspDirectives },
          { key: "Referrer-Policy", value: "no-referrer" },
          ...(!isDev
            ? [{ key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" }]
            : []),
          {
            key: "Permissions-Policy",
            value: "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
          },
        ],
      },
    ];
  },
  experimental: {
    proxyTimeout: 120_000,
  },
  async rewrites() {
    // Strictly proxy ONLY isolated /api/v1/admin/* endpoints.
    return [
      {
        source: "/api/v1/admin/:path*",
        destination: `${apiOrigin}/api/v1/admin/:path*`,
      },
    ];
  },
};

export default nextConfig;
