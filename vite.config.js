import { defineConfig } from "vite";

// Frontend dev server. Must stay on 5500 — that's the redirect_uri registered
// for the Google OAuth client in index.html. /scan is proxied to the Flask
// backend (server.py on :5000) so the browser stays same-origin (no CORS).
export default defineConfig({
  server: {
    // Bind IPv4 explicitly: the Google OAuth redirect_uri is http://127.0.0.1:5500.
    host: "127.0.0.1",
    port: 5500,
    strictPort: true,
    proxy: {
      "/scan": {
        target: "http://127.0.0.1:5001",
        changeOrigin: true,
      },
      "/recommend": {
        target: "http://127.0.0.1:5001",
        changeOrigin: true,
      },
    },
  },
});
