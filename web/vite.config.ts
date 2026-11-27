import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` proxies the API to a running `trigpoint --no-open` on 7420.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../src/trigpoint/web/dist", emptyOutDir: true, chunkSizeWarningLimit: 2000 },
  server: { proxy: { "/api": "http://127.0.0.1:7420" } },
});
