import React from "react";

export default function Loading() {
  return (
    <div className="mx-auto flex min-h-[50vh] w-full max-w-5xl items-center justify-center px-4">
      <div className="ios-card h-32 w-full animate-pulse" aria-label="Loading" />
    </div>
  );
}
