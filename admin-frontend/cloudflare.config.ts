import { bindings, defineConfig, defineWorker } from "cf/config";

export default defineConfig({
  worker: defineWorker({
    name: "pdf-chatbot-admin",
    entrypoint: "vinext/server/fetch-handler",
    compatibilityDate: "2026-12-26",
    domains: ["admin.pdfchatbot.dpdns.org"],
    workersDev: true,
    assets: {
      htmlHandling: "none",
      notFoundHandling: "none",
      runWorkerFirst: ["/*", "!/_next/static/*", "!/*/_next/static/*"],
    },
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
      ASSETS: bindings.assets(),
    },
  }),
});
