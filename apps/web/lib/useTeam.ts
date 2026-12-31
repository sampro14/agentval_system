"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./errors";

/** Loads team data once per `key`. `reload` loads it again, for use after a change. */
export function useTeam<T>(key: string, fetcher: () => Promise<T>) {
  const [loaded, setLoaded] = useState<{ key: string; data?: T; error?: Error }>();
  const latest = useRef(fetcher);
  useEffect(() => {
    latest.current = fetcher;
  });
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let cancelled = false;
    latest
      .current()
      .then((data) => !cancelled && setLoaded({ key, data }))
      .catch((error) => !cancelled && setLoaded({ key, error: error as Error }));
    return () => {
      cancelled = true;
    };
  }, [key, version]);
  const reload = useCallback(() => setVersion((n) => n + 1), []);
  const current = loaded?.key === key ? loaded : undefined; // never show one item's data under another's URL
  return { data: current?.data, error: current?.error, reload };
}

export const needsLogin = (error: Error | undefined) => error instanceof ApiError && error.status === 401;
