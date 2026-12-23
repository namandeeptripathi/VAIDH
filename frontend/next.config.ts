import type { NextConfig } from "next";

function resolveProxyBackendOrigin(): string {
  const raw =
    process.env.VAIDH_BACKEND_ORIGIN?.trim() ||
    process.env.NEXT_PUBLIC_API_BASE_URL?.trim() ||
    "";
  if (!raw) {
    if (process.env.NODE_ENV === "production") {
      throw new Error(
        "NEXT_PUBLIC_API_BASE_URL must be configured for production builds.",
      );
    }
    return "http://localhost:8000";
  }

  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error("Backend proxy origin must be a valid http(s) URL.");
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("Backend proxy origin must use http:// or https://.");
  }
  if (parsed.username || parsed.password) {
    throw new Error("Backend proxy origin must not embed credentials.");
  }

  return `${parsed.protocol}//${parsed.host}`;
}

const backendOrigin = resolveProxyBackendOrigin();

const nextConfig: NextConfig = {
  reactStrictMode: true,
  async rewrites() {
    return [
      {
        source: "/api/v1/:path*",
        destination: `${backendOrigin}/api/v1/:path*`,
      },
    ];
  },
};

export default nextConfig;
