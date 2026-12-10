/** @type {import('next').NextConfig} */
// "standalone" makes `next build` emit a small self-contained server (used by the Dockerfile).
const nextConfig = { reactStrictMode: true, output: "standalone" };
export default nextConfig;
