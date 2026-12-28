import { bindings, defineConfig, defineWorker } from "cf/config";

export default defineConfig({
  worker: defineWorker({
    name: "pdf-chatbot-api-proxy",
    entrypoint: "./src/index.ts",
    compatibilityDate: "2026-12-28",
    domains: ["api.pdfchatbot.dpdns.org"],
    workersDev: false,
    previewUrls: false,
    observability: {
      enabled: true,
      redactQueryString: true,
      logs: {
        enabled: true,
        invocationLogs: true,
      },
      traces: {
        enabled: true,
        headSamplingRate: 0.05,
      },
    },
    env: {
      API_ORIGIN: bindings.text("https://pdf-chatbot-api-2qym.onrender.com"),
    },
  }),
});
