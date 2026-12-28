// A value that follows `value` at most once every `ms` milliseconds (the latest one always lands).
// `ms` 0: the value itself, unchanged. Used for the token text under reduced motion (plan §11.5:
// "token 每 500 ms 更新整段").

import { useEffect, useRef, useState } from "react";

export function useThrottled<T>(value: T, ms: number): T {
  const [shown, setShown] = useState(value);
  // When the shown value last changed; null until then, so the first change always lands at once.
  const last = useRef<number | null>(null);
  useEffect(() => {
    if (ms <= 0 || Object.is(value, shown)) return;
    const land = () => {
      last.current = Date.now();
      setShown(value);
    };
    const wait = last.current === null ? 0 : last.current + ms - Date.now();
    if (wait <= 0) {
      land();
      return;
    }
    const id = setTimeout(land, wait);
    return () => clearTimeout(id);
  }, [value, ms, shown]);
  return ms <= 0 ? value : shown;
}
