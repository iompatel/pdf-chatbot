export interface Env {
  KEEPALIVE_URL: string;
}

const keepaliveWorker = {
  async scheduled(_controller: unknown, env: Env, ctx: { waitUntil(p: Promise<unknown>): void }): Promise<void> {
    const url = env.KEEPALIVE_URL;
    if (!url || !url.startsWith("https://")) return;

    const ping = (async () => {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 35_000);
      try {
        const res = await fetch(url, {
          method: "GET",
          signal: controller.signal,
          headers: { "User-Agent": "pdf-chatbot-keepalive/1.0" },
        });
        console.log(`keepalive ${url} -> HTTP ${res.status}`);
      } catch (err) {
        console.error(`keepalive failed for ${url}:`, err);
      } finally {
        clearTimeout(timeout);
      }
    })();

    ctx.waitUntil(ping);
  },
};

export default keepaliveWorker;
