import type { NextConfig } from "next";

const apiOrigin =
  process.env.API_PROXY_TARGET || process.env.NEXT_PUBLIC_API_ORIGIN || "http://127.0.0.1:8000";

const isDev = process.env.NODE_ENV !== "production";
const firebaseAuthDomain = (process.env.NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN || "").trim();
const firebaseFrameSrc = firebaseAuthDomain ? ` https://${firebaseAuthDomain}` : "";
const cspDirectives = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""} https://apis.google.com`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob: https:",
  "font-src 'self' data:",
  "connect-src 'self' https://*.googleapis.com https://securetoken.googleapis.com https://identitytoolkit.googleapis.com",
  "worker-src 'self' blob:",
  `frame-src 'self' https://*.firebaseapp.com https://accounts.google.com${firebaseFrameSrc}`,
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
  turbopack: {},
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          {
            key: "Content-Security-Policy",
            value: cspDirectives,
          },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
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
  webpack: (config) => {
    config.resolve.alias = {
      ...config.resolve.alias,
      canvas: false,
    };
    return config;
  },
  experimental: {
    // Quiz/Q&A generation waits on the LLM; keep Next's dev/start rewrite proxy from
    // aborting slow provider responses at its 30s default.
    proxyTimeout: 120_000,
    optimizePackageImports: ["lucide-react", "motion"],
  },
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${apiOrigin}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
