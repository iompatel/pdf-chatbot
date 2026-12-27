import React from "react";
import Link from "next/link";

export default function NotFound() {
  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)] px-4">
      <div className="ios-card w-full max-w-md space-y-4 p-7 text-center">
        <p className="text-[12px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">404</p>
        <h1 className="text-[22px] font-bold tracking-tight">Page not found</h1>
        <p className="text-[14px] text-[var(--text-secondary)]">
          The page you are looking for does not exist or was moved.
        </p>
        <Link href="/" className="ios-btn-primary inline-block rounded-full px-5 py-2 text-[13.5px]">
          Back home
        </Link>
      </div>
    </div>
  );
}
