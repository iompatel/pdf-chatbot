#!/usr/bin/env python3
"""Lightweight production health, endpoint isolation, and LLM model monitor.

Uses only the Python standard library so GitHub Actions runs finish in seconds
with zero package installs and zero impact on the deployed app.

Optional env vars (store credentials strictly in GitHub Actions Secrets):
  API_URL               Base URL of backend API (e.g. https://pdf-chatbot-api-2qym.onrender.com)
  WEB_URL               Base URL of public frontend
  ADMIN_URL             Base URL of isolated admin console
  LLM_BASE_URL          OpenAI-compatible API base (e.g. https://integrate.api.nvidia.com/v1)
  LLM_API_KEY           Provider API key (secret)
  LLM_MODEL             Active model ID (auto-read from Render if unset and Render creds exist)
  LLM_FALLBACK_MODELS   Comma-separated fallback model IDs in preference order
  LLM_AUTO_SWITCH       "true" to automatically update LLM_MODEL on Render when missing
  RENDER_API_KEY        Render API key (secret; required only for auto-switch / live model read)
  RENDER_SERVICE_ID     Render web service ID (required only for auto-switch / live model read)
  SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASSWORD / SMTP_FROM / SMTP_TO / SMTP_TLS
  REPORT_MODE           "always" (daily digest) | "failures" (alert only on issue or model switch)
"""

from __future__ import annotations

import json
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any


@dataclass
class CheckResult:
    name: str
    status: str  # "OK" | "WARN" | "FAIL" | "SKIP"
    detail: str
    latency_ms: int = 0


def redact(text: str) -> str:
    """Strip common credential patterns before logging, summarizing, or emailing."""
    out = str(text or "")
    out = re.sub(r"postgres(?:ql)?(?:\+[a-z0-9]+)?://\S+", "<REDACTED_URL>", out)
    out = re.sub(r"(?:nvapi-|sk-|rnd_|npg_)[A-Za-z0-9_-]+", "<REDACTED_KEY>", out)
    out = re.sub(r"Bearer\s+\S+", "Bearer <REDACTED>", out, flags=re.IGNORECASE)
    return out


def http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: Any | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, str], str, int]:
    t0 = time.perf_counter()
    req_headers = {"User-Agent": "pdf-chatbot-health-monitor/1.0", "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            ms = int((time.perf_counter() - t0) * 1000)
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, body, ms
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        ms = int((time.perf_counter() - t0) * 1000)
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, body, ms
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        return 0, {}, redact(f"{type(exc).__name__}: {exc}"), ms


def _parse_json(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def check_endpoints(api_url: str, web_url: str, admin_url: str) -> list[CheckResult]:
    results: list[CheckResult] = []
    api = api_url.rstrip("/")
    web = web_url.rstrip("/")
    admin = admin_url.rstrip("/")

    st, _h, body, ms = http_json(f"{api}/livez")
    data = _parse_json(body)
    results.append(
        CheckResult(
            "API Liveness (/livez)",
            "OK" if st == 200 and data.get("status") == "ok" else "FAIL",
            f"HTTP {st}" + ("" if st == 200 else f" ({redact(body)[:120]})"),
            ms,
        )
    )

    st, _h, body, ms = http_json(f"{api}/health")
    data = _parse_json(body)
    db_ok = data.get("database") == "ok"
    storage_ok = data.get("storage") == "ok"
    if st == 200 and db_ok and storage_ok:
        results.append(CheckResult("Database (Neon)", "OK", "database=ok", ms))
        results.append(CheckResult("Object Storage (S3/B2)", "OK", "storage=ok", ms))
    else:
        results.append(
            CheckResult(
                "Database (Neon)",
                "OK" if db_ok else "FAIL",
                f"database={data.get('database', 'unknown')} (HTTP {st})",
                ms,
            )
        )
        results.append(
            CheckResult(
                "Object Storage (S3/B2)",
                "OK" if storage_ok else "WARN",
                f"storage={data.get('storage', 'unknown')} (HTTP {st}; check B2 daily cap/keys if unavailable)",
                ms,
            )
        )

    st, _h, _b, ms = http_json(f"{web}/")
    results.append(CheckResult("Public Web (/)", "OK" if st == 200 else "FAIL", f"HTTP {st}", ms))

    st, _h, body, ms = http_json(f"{web}/api/v1/auth/providers")
    pdata = _parse_json(body)
    if st == 200 and pdata.get("firebase") is True:
        results.append(CheckResult("Public Auth Providers", "OK", "firebase=true, apple=false", ms))
    else:
        results.append(CheckResult("Public Auth Providers", "WARN" if st == 200 else "FAIL", f"HTTP {st} {redact(body)[:100]}", ms))

    st, _h, _b, ms = http_json(f"{web}/admin")
    results.append(
        CheckResult(
            "Admin Isolation (public /admin)",
            "OK" if st == 404 else "FAIL",
            f"HTTP {st} (expected 404)",
            ms,
        )
    )

    st, hdrs, _b, ms = http_json(f"{admin}/login")
    has_noindex = "noindex" in hdrs.get("x-robots-tag", "").lower()
    results.append(
        CheckResult(
            "Admin Console (/login)",
            "OK" if st == 200 and has_noindex else ("WARN" if st == 200 else "FAIL"),
            f"HTTP {st}, noindex={has_noindex}",
            ms,
        )
    )

    st, _h, _b, ms = http_json(f"{admin}/api/v1/admin/auth/ping")
    results.append(CheckResult("Admin API Proxy (/ping)", "OK" if st == 200 else "FAIL", f"HTTP {st}", ms))
    return results


def fetch_render_env(service_id: str, render_api_key: str) -> tuple[list[dict[str, str]], dict[str, str]]:
    st, _h, body, _ms = http_json(
        f"https://api.render.com/v1/services/{service_id}/env-vars?limit=100",
        headers={"Authorization": f"Bearer {render_api_key}"},
    )
    if st != 200:
        raise RuntimeError(f"Render env-vars fetch failed: HTTP {st}")
    raw = json.loads(body)
    items: list[dict[str, str]] = []
    lookup: dict[str, str] = {}
    for entry in raw:
        ev = entry.get("envVar", entry)
        k = str(ev.get("key", ""))
        v = str(ev.get("value", ""))
        items.append({"key": k, "value": v})
        lookup[k] = v
    return items, lookup


def build_updated_env_payload(items: list[dict[str, str]], key: str, value: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    found = False
    for item in items:
        if item["key"] == key:
            out.append({"key": key, "value": value})
            found = True
        else:
            out.append({"key": item["key"], "value": item["value"]})
    if not found:
        out.append({"key": key, "value": value})
    return out


def pick_fallback_model(available_ids: set[str], fallback_candidates: list[str]) -> str | None:
    for candidate in fallback_candidates:
        if candidate in available_ids:
            return candidate
    return None


def update_render_llm_model(service_id: str, render_api_key: str, new_model: str) -> None:
    items, _lookup = fetch_render_env(service_id, render_api_key)
    payload = build_updated_env_payload(items, "LLM_MODEL", new_model)
    st, _h, body, _ms = http_json(
        f"https://api.render.com/v1/services/{service_id}/env-vars",
        method="PUT",
        headers={"Authorization": f"Bearer {render_api_key}"},
        payload=payload,
    )
    if st not in {200, 201}:
        raise RuntimeError(f"Render env-vars PUT failed: HTTP {st} {redact(body)[:120]}")
    st_dep, _h, dep_body, _ms = http_json(
        f"https://api.render.com/v1/services/{service_id}/deploys",
        method="POST",
        headers={"Authorization": f"Bearer {render_api_key}"},
        payload={},
    )
    if st_dep not in {200, 201, 202}:
        raise RuntimeError(f"Render deploy trigger failed: HTTP {st_dep} {redact(dep_body)[:120]}")


def check_llm(env: dict[str, str]) -> tuple[list[CheckResult], bool]:
    base_url = (env.get("LLM_BASE_URL") or "").strip().rstrip("/")
    api_key = (env.get("LLM_API_KEY") or "").strip()
    configured_model = (env.get("LLM_MODEL") or "").strip()
    render_key = (env.get("RENDER_API_KEY") or "").strip()
    render_service = (env.get("RENDER_SERVICE_ID") or "").strip()
    auto_switch = (env.get("LLM_AUTO_SWITCH") or "").strip().lower() in {"1", "true", "yes"}
    fallbacks = [m.strip() for m in (env.get("LLM_FALLBACK_MODELS") or "").split(",") if m.strip()]

    if not base_url or not api_key:
        return [CheckResult("LLM Model Check", "SKIP", "LLM_BASE_URL / LLM_API_KEY secret not set")], False

    if not configured_model and render_key and render_service:
        try:
            _items, lookup = fetch_render_env(render_service, render_key)
            configured_model = (lookup.get("LLM_MODEL") or "").strip()
        except Exception as exc:
            return [CheckResult("LLM Model Check", "WARN", f"Could not read LLM_MODEL from Render: {redact(str(exc))}")], False

    st, _h, body, ms = http_json(
        f"{base_url}/models",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    if st != 200:
        return [CheckResult("LLM Provider (/models)", "FAIL", f"HTTP {st} ({redact(body)[:120]})", ms)], False

    parsed = _parse_json(body)
    items = parsed.get("data") if isinstance(parsed.get("data"), list) else []
    available_ids = {str(m.get("id")) for m in items if isinstance(m, dict) and m.get("id")}
    results = [CheckResult("LLM Provider (/models)", "OK", f"{len(available_ids)} models reachable", ms)]

    if not configured_model:
        results.append(CheckResult("Active LLM Model", "WARN", "LLM_MODEL not specified in secrets or Render"))
        return results, False

    if configured_model in available_ids:
        results.append(CheckResult("Active LLM Model", "OK", f"{configured_model} is live", ms))
        return results, False

    replacement = pick_fallback_model(available_ids, fallbacks)
    if not replacement:
        results.append(
            CheckResult(
                "Active LLM Model",
                "FAIL",
                f"{configured_model} missing from provider; no healthy fallback in LLM_FALLBACK_MODELS",
            )
        )
        return results, False

    if auto_switch and render_key and render_service:
        try:
            update_render_llm_model(render_service, render_key, replacement)
            results.append(
                CheckResult(
                    "LLM Auto-Switch",
                    "WARN",
                    f"Switched {configured_model} -> {replacement} on Render and triggered deploy",
                )
            )
            return results, True
        except Exception as exc:
            results.append(
                CheckResult(
                    "LLM Auto-Switch",
                    "FAIL",
                    f"Wanted {configured_model} -> {replacement}, but Render update failed: {redact(str(exc))}",
                )
            )
            return results, False

    results.append(
        CheckResult(
            "Active LLM Model",
            "FAIL",
            f"{configured_model} missing; suggested fallback: {replacement} (enable LLM_AUTO_SWITCH=true + Render secrets to auto-switch)",
        )
    )
    return results, False


def render_markdown_report(results: list[CheckResult], timestamp: str, switched: bool) -> str:
    has_fail = any(r.status == "FAIL" for r in results)
    has_warn = any(r.status == "WARN" for r in results)
    badge = "FAIL" if has_fail else ("WARN" if has_warn else "ALL OK")
    lines = [
        f"## PDF Chatbot Health Monitor — {badge}",
        "",
        f"- **Checked at (UTC):** `{timestamp}`",
        f"- **LLM model auto-switched:** `{'yes' if switched else 'no'}`",
        "",
        "| Check | Status | Latency | Detail |",
        "| --- | --- | --- | --- |",
    ]
    for r in results:
        lat = f"{r.latency_ms} ms" if r.latency_ms else "-"
        lines.append(f"| {r.name} | **{r.status}** | {lat} | {r.detail} |")
    lines.append("")
    return "\n".join(lines)


def send_email_report(env: dict[str, str], subject: str, body: str) -> bool:
    host = (env.get("SMTP_HOST") or "").strip()
    user = (env.get("SMTP_USER") or "").strip()
    password = (env.get("SMTP_PASSWORD") or "").strip()
    to_addr = (env.get("SMTP_TO") or env.get("SMTP_USER") or "").strip()
    from_addr = (env.get("SMTP_FROM") or user).strip()
    port = int((env.get("SMTP_PORT") or "587").strip() or "587")
    use_tls = (env.get("SMTP_TLS") or "true").strip().lower() in {"1", "true", "yes"}

    if not (host and user and password and to_addr):
        print("EMAIL: skipped (SMTP_HOST / SMTP_USER / SMTP_PASSWORD secrets not fully configured)")
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(redact(body))

    if use_tls:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
            smtp.login(user, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP_SSL(host, port, timeout=20, context=ssl.create_default_context()) as smtp:
            smtp.login(user, password)
            smtp.send_message(msg)
    print("EMAIL: sent")
    return True


def main() -> int:
    env = dict(os.environ)
    api_url = (env.get("API_URL") or "https://pdf-chatbot-api-2qym.onrender.com").strip()
    web_url = (env.get("WEB_URL") or "https://pdf-chatbot-web.pdfchatbot5.workers.dev").strip()
    admin_url = (env.get("ADMIN_URL") or "https://pdf-chatbot-admin.pdfchatbot5.workers.dev").strip()
    report_mode = (env.get("REPORT_MODE") or "always").strip().lower()

    results = check_endpoints(api_url, web_url, admin_url)
    llm_results, switched = check_llm(env)
    results.extend(llm_results)

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    has_fail = any(r.status == "FAIL" for r in results)
    has_warn = any(r.status == "WARN" for r in results)
    markdown = render_markdown_report(results, ts, switched)
    print(markdown)

    summary_path = env.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")

    should_email = report_mode == "always" or has_fail or has_warn or switched
    if should_email:
        tag = "ACTION NEEDED" if has_fail else ("SWITCHED" if switched else ("WARNING" if has_warn else "ALL OK"))
        plain_lines = [f"PDF Chatbot Health Monitor ({tag}) - {ts}", ""]
        for r in results:
            plain_lines.append(f"[{r.status}] {r.name}: {r.detail}" + (f" ({r.latency_ms} ms)" if r.latency_ms else ""))
        try:
            send_email_report(env, f"[PDF Chatbot] {tag} — Health & LLM Monitor", "\n".join(plain_lines))
        except Exception as exc:
            print(f"EMAIL_ERROR: {redact(str(exc))}")
    else:
        print("EMAIL: skipped (REPORT_MODE=failures and all checks are OK)")

    return 1 if has_fail else 0


if __name__ == "__main__":
    sys.exit(main())
