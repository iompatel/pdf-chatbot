"use client";

import React, { useEffect } from "react";
import Link from "next/link";

export default function AdminError({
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
    <div className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)] px-4">
      <div className="ios-card w-full max-w-md space-y-4 p-7 text-center">
        <h1 className="text-[22px] font-bold tracking-tight">Something went wrong</h1>
        <p className="text-[14px] text-[var(--text-secondary)]">
          The Admin Console hit an unexpected error. You can retry or return to the overview.
        </p>
        <div className="flex justify-center gap-2">
          <button type="button" onClick={recover} className="ios-btn-primary rounded-full px-5 py-2 text-[13.5px]">
            Try again
          </button>
          <Link href="/" className="ios-btn-secondary rounded-full px-5 py-2 text-[13.5px]">
            Overview
          </Link>
        </div>
      </div>
    </div>
  );
}
