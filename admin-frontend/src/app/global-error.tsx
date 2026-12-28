"use client";

import React, { useEffect } from "react";

export default function AdminGlobalError({
  error,
  reset,
  retry,
}: {
  error: Error & { digest?: string };
  reset?: () => void;
  retry?: () => void;
}) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  const recover = () => {
    if (reset) reset();
    else if (retry) retry();
    else window.location.reload();
  };

  return (
    <html lang="en">
      <body style={{ fontFamily: "system-ui, sans-serif", margin: 0 }}>
        <div
          style={{
            minHeight: "100vh",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: 24,
            background: "#f5f5f7",
            color: "#1d1d1f",
          }}
        >
          <div style={{ maxWidth: 420, textAlign: "center" }}>
            <h1 style={{ fontSize: 22, marginBottom: 8 }}>Something went wrong</h1>
            <p style={{ fontSize: 14, color: "#6e6e73", marginBottom: 18 }}>
              The Admin Console hit an unexpected error. Please try again.
            </p>
            <button
              type="button"
              onClick={recover}
              style={{
                border: 0,
                borderRadius: 999,
                padding: "10px 18px",
                background: "#007aff",
                color: "#fff",
                cursor: "pointer",
                fontSize: 14,
              }}
            >
              Reload
            </button>
          </div>
        </div>
      </body>
    </html>
  );
}
