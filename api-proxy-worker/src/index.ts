export interface Env {
  API_ORIGIN: string;
}

const HOP_BY_HOP_REQUEST_HEADERS = [
  "host",
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
];

const HOP_BY_HOP_RESPONSE_HEADERS = [
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
];

const apiProxyWorker = {
  async fetch(request: Request, env: Env): Promise<Response> {
    const rawOrigin = (env.API_ORIGIN || "").trim().replace(/\/+$/, "");
    let originUrl: URL | null = null;
    try {
      originUrl = new URL(rawOrigin);
    } catch {
      originUrl = null;
    }
    if (
      !originUrl ||
      originUrl.protocol !== "https:" ||
      !originUrl.hostname ||
      originUrl.username ||
      originUrl.password
    ) {
      return new Response(
        JSON.stringify({ detail: "API proxy origin is misconfigured." }),
        {
          status: 500,
          headers: { "content-type": "application/json", "cache-control": "no-store" },
        },
      );
    }

    const incomingUrl = new URL(request.url);
    // Assign pathname on the parsed origin so "//host" or "/\\host" paths can never
    // pivot the upstream target to another host. Collapse repeated leading slashes.
    const safePath = incomingUrl.pathname.replace(/^\/{2,}/, "/");
    const targetUrl = new URL(originUrl.toString());
    targetUrl.pathname = safePath;
    targetUrl.search = incomingUrl.search;

    const headers = new Headers(request.headers);
    for (const h of HOP_BY_HOP_REQUEST_HEADERS) {
      headers.delete(h);
    }
    // Drop any client-supplied forwarding headers before setting trusted ones.
    headers.delete("forwarded");
    headers.delete("x-forwarded-for");
    headers.delete("x-forwarded-host");
    headers.delete("x-forwarded-proto");
    headers.delete("x-real-ip");
    headers.set("x-forwarded-host", incomingUrl.host);
    headers.set("x-forwarded-proto", "https");
    const clientIp = request.headers.get("cf-connecting-ip");
    if (clientIp) {
      headers.set("x-real-ip", clientIp);
      headers.set("x-forwarded-for", clientIp);
    }

    const method = request.method.toUpperCase();
    const hasBody = method !== "GET" && method !== "HEAD";

    try {
      const upstream = await fetch(targetUrl.toString(), {
        method,
        headers,
        body: hasBody ? request.body : undefined,
        redirect: "manual",
      });

      const responseHeaders = new Headers(upstream.headers);
      for (const h of HOP_BY_HOP_RESPONSE_HEADERS) {
        responseHeaders.delete(h);
      }
      return new Response(upstream.body, {
        status: upstream.status,
        statusText: upstream.statusText,
        headers: responseHeaders,
      });
    } catch (err) {
      console.error(
        JSON.stringify({
          msg: "api_proxy_upstream_error",
          path: incomingUrl.pathname,
          error: err instanceof Error ? err.message : String(err),
        }),
      );
      return new Response(
        JSON.stringify({ detail: "Upstream API is temporarily unreachable. Please retry." }),
        {
          status: 502,
          headers: {
            "content-type": "application/json",
            "cache-control": "no-store",
            "retry-after": "3",
          },
        },
      );
    }
  },
};

export default apiProxyWorker;
