"use client";

import { useEffect, useState } from "react";
import { ApiResponseError } from "@/lib/api";

export default function RetryAction({ error, busy, onRetry, className }: {
  error: unknown;
  busy: boolean;
  onRetry: () => void;
  className?: string;
}) {
  const [readyError, setReadyError] = useState<unknown>(null);
  const delay = error instanceof ApiResponseError ? error.retryAfterMs : null;
  useEffect(() => {
    if (!delay) return;
    const timer = window.setTimeout(() => setReadyError(error), delay);
    return () => window.clearTimeout(timer);
  }, [error, delay]);

  const waiting = Boolean(delay && readyError !== error);
  return <button type="button" disabled={busy || waiting} onClick={onRetry} className={className}>
    {busy ? "Retrying…" : waiting ? "Wait before retrying" : "Try again"}
  </button>;
}
