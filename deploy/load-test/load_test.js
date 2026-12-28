import http from "k6/http";
import { check, sleep } from "k6";

const BASE_URL = (__ENV.BASE_URL || "https://pdf-chatbot-api-2qym.onrender.com").replace(/\/+$/, "");

export const options = {
  stages: [
    { duration: "15s", target: 10 },
    { duration: "30s", target: 25 },
    { duration: "15s", target: 0 },
  ],
  thresholds: {
    http_req_failed: ["rate<0.02"],
    "http_req_duration{endpoint:livez}": ["p(95)<350", "p(99)<700"],
    "http_req_duration{endpoint:providers}": ["p(95)<500"],
  },
};

export default function () {
  const live = http.get(`${BASE_URL}/livez`, { tags: { endpoint: "livez" } });
  check(live, {
    "livez 200": (r) => r.status === 200,
    "livez ok": (r) => r.json("status") === "ok",
  });

  const providers = http.get(`${BASE_URL}/api/v1/auth/providers`, { tags: { endpoint: "providers" } });
  check(providers, {
    "providers 200": (r) => r.status === 200,
  });

  sleep(0.5);
}
