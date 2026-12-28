import assert from "node:assert/strict";
import test from "node:test";

import apiProxyWorker from "../src/index.ts";

const ORIGIN = "https://origin.example";

async function callWorker(url, init = {}) {
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (input, requestInit) => {
    calls.push({ url: String(input), init: requestInit });
    return new Response("upstream-ok", { status: 200, headers: { "content-type": "text/plain" } });
  };
  try {
    const res = await apiProxyWorker.fetch(new Request(url, init), { API_ORIGIN: ORIGIN });
    return { res, calls };
  } finally {
    globalThis.fetch = originalFetch;
  }
}

test("proxy keeps request on configured origin for double-slash paths", async () => {
  const { res, calls } = await callWorker("https://api.pdfchatbot.dpdns.org//evil.example/x?q=1");
  assert.equal(res.status, 200);
  assert.equal(calls.length, 1);
  const target = new URL(calls[0].url);
  assert.equal(target.origin, ORIGIN);
  assert.equal(target.pathname, "/evil.example/x");
  assert.equal(target.search, "?q=1");
});

test("proxy keeps request on configured origin for backslash paths", async () => {
  const { calls } = await callWorker("https://api.pdfchatbot.dpdns.org/\\evil.example/x");
  assert.equal(calls.length, 1);
  const target = new URL(calls[0].url);
  assert.equal(target.origin, ORIGIN);
  assert.ok(!target.pathname.startsWith("//"));
});

test("proxy replaces client-supplied forwarding headers with Cloudflare client IP", async () => {
  const { res, calls } = await callWorker("https://api.pdfchatbot.dpdns.org/livez", {
    headers: {
      "x-forwarded-for": "198.51.100.7",
      "x-real-ip": "198.51.100.7",
      "x-forwarded-host": "evil.example",
      "x-forwarded-proto": "http",
      forwarded: "for=198.51.100.7",
      "cf-connecting-ip": "203.0.113.5",
    },
  });
  assert.equal(res.status, 200);
  const headers = new Headers(calls[0].init.headers);
  assert.equal(headers.get("x-forwarded-for"), "203.0.113.5");
  assert.equal(headers.get("x-real-ip"), "203.0.113.5");
  assert.equal(headers.get("x-forwarded-host"), "api.pdfchatbot.dpdns.org");
  assert.equal(headers.get("x-forwarded-proto"), "https");
  assert.equal(headers.get("forwarded"), null);
});

test("proxy rejects non-https or malformed origin", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => {
    throw new Error("fetch should not be called");
  };
  try {
    const res = await apiProxyWorker.fetch(new Request("https://api.pdfchatbot.dpdns.org/livez"), {
      API_ORIGIN: "http://origin.example",
    });
    assert.equal(res.status, 500);
  } finally {
    globalThis.fetch = originalFetch;
  }
});
