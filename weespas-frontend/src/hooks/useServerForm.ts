// A form that starts from — and follows — what the server holds, without ever wiping what a person is typing.
//
//   * While the form is untouched it is re-seeded whenever an answer carries different values (first load, a
//     change made elsewhere, a re-read).
//   * Once the person has edited it, a background re-read no longer touches it: their input stays until they
//     save. (Found by e2e/shop-operations.e2e.cjs on the mobile project, 2026-12-07: the re-read that follows a
//     save landed between two clicks and put a checkbox back, so the next save sent something else than what
//     the screen showed.)
//   * `accept(values)` — after a successful save: the form becomes the server's answer and is untouched again.
import { useCallback, useEffect, useRef, useState } from 'react';

export function useServerForm<T>(server: T | undefined) {
  const [form, setForm] = useState<T | undefined>(server);
  const dirty = useRef(false);
  const stamp = server === undefined ? '' : JSON.stringify(server);
  useEffect(() => {
    if (server !== undefined && !dirty.current) setForm(server);
  }, [stamp]); // eslint-disable-line react-hooks/exhaustive-deps
  const edit = useCallback((next: T) => {
    dirty.current = true;
    setForm(next);
  }, []);
  const accept = useCallback((values: T) => {
    dirty.current = false;
    setForm(values);
  }, []);
  return [form, edit, accept] as const;
}
