import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// GitHub Pages serves the app under /<repo>/; set VITE_BASE=/verified-rag/ for that build.
export default defineConfig({
  base: process.env.VITE_BASE ?? "/",
  plugins: [react()],
  build: { sourcemap: false },
});
