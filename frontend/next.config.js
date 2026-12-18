/** @type {import('next').NextConfig} */
// Same-origin rewrites are only a local-development fallback. Production uses
// NEXT_PUBLIC_API_URL in the browser so SSE is not buffered by host rewrites.
const apiUrl = (process.env.API_URL || "").replace(/\/+$/, "");
const useLocalRewrites =
  process.env.NODE_ENV !== "production" &&
  !process.env.NEXT_PUBLIC_API_URL &&
  Boolean(apiUrl);

const nextConfig = {
  reactStrictMode: true,
  swcMinify: true,
  async rewrites() {
    if (!useLocalRewrites) return [];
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
