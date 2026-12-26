import { defineConfig, type Plugin } from "vite";
import vinext from "vinext";
import { cloudflare } from "@cloudflare/vite-plugin";

function stubCanvasPlugin(): Plugin {
  const virtualId = "\0canvas-stub";
  return {
    name: "stub-canvas",
    enforce: "pre",
    resolveId(id) {
      if (id === "canvas") return virtualId;
    },
    load(id) {
      if (id === virtualId) return "export default {};";
    },
  };
}

export default defineConfig({
  plugins: [
    stubCanvasPlugin(),
    vinext(),
    cloudflare({
      viteEnvironment: {
        name: "rsc",
        childEnvironments: ["ssr"],
      },
    }),
  ],
});
