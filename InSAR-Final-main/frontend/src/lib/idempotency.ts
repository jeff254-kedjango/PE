/**
 * The Idempotency-Key of one decision attempt (twin API: 8–200 characters of letters, digits, `. _ : -`).
 *
 * The key is not a secret — the API namespaces it by the reviewer and binds it to the request — but two decisions
 * of one reviewer must never share one, so it comes from the platform's cryptographic generator:
 * `crypto.randomUUID()` where it exists (secure contexts), else 128 bits from `crypto.getRandomValues()` (available
 * on plain http too, where `randomUUID` is not). `Math.random()` is the last resort only where there is no Web
 * Crypto at all, and then with the time in front of it.
 */
export function newIdempotencyKey(source: Partial<Pick<Crypto, "randomUUID" | "getRandomValues">> | undefined = globalThis.crypto): string {
  if (source?.randomUUID) return source.randomUUID();
  if (source?.getRandomValues) {
    const bytes = new Uint8Array(16);
    source.getRandomValues(bytes);
    return "k-" + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }
  return `k-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}
