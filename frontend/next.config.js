/** @type {import('next').NextConfig} */
const path = require('path');

const securityHeaders = [
  { key: 'X-Content-Type-Options', value: 'nosniff' },
  { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
  { key: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=(), payment=()' },
  { key: 'X-Frame-Options', value: 'DENY' },
];

const nextConfig = {
  outputFileTracingRoot: path.join(__dirname),
  ...(process.env.NEXT_PUBLIC_POS_TRAINING === '1' ? {
    output: 'standalone',
    compress: false,
    async rewrites() { return [{ source: '/api/:path*', destination: 'http://127.0.0.1:8430/api/:path*' }]; },
  } : {}),
  async headers() {
    return [{ source: '/:path*', headers: securityHeaders }];
  },
};

module.exports = nextConfig;
