/** @type {import('next').NextConfig} */
// Server-side proxy target. On Vercel set API_URL to the Render backend URL.
// NEXT_PUBLIC_API_URL is only for direct browser calls (see frontend/.env.example);
// when unset the browser uses same-origin rewrites below. The localhost default
// is a local-dev convenience only and is overridden in production via API_URL.
const apiUrl = (
  process.env.API_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  "http://localhost:8000"
).replace(/\/+$/, "");

const nextConfig = {
  reactStrictMode: true,
  swcMinify: true,
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${apiUrl}/api/:path*` },
      { source: "/health", destination: `${apiUrl}/health` },
      { source: "/ready", destination: `${apiUrl}/ready` },
    ];
  },
  images: {
    remotePatterns: [
      {
        protocol: "https",
        hostname: "**",
      },
    ],
  },
  webpack: (config) => {
    config.module.rules.push({
      test: /\.svg$/i,
      issuer: /\.[jt]sx?$/,
      use: ["@svgr/webpack"],
    });
    return config;
  },
};

module.exports = nextConfig;
