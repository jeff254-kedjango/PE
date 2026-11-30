import { describe, expect, it } from "vitest";

import { newIdempotencyKey } from "./idempotency";

const ACCEPTED = /^[A-Za-z0-9._:-]{8,200}$/; // what the twin API accepts in the Idempotency-Key header

describe("newIdempotencyKey", () => {
  it("uses randomUUID where the platform has it", () => {
    const key = newIdempotencyKey({ randomUUID: () => "123e4567-e89b-42d3-a456-426614174000" });
    expect(key).toBe("123e4567-e89b-42d3-a456-426614174000");
    expect(key).toMatch(ACCEPTED);
  });

  it("falls back to 128 bits of getRandomValues, never to Math.random, on a page without randomUUID", () => {
    let asked = 0;
    const getRandomValues = <T extends ArrayBufferView | null>(array: T): T => {
      asked += 1;
      if (array instanceof Uint8Array) array.forEach((_, i) => (array[i] = (i * 37 + 11) % 256));
      return array;
    };
    const key = newIdempotencyKey({ getRandomValues });
    expect(asked).toBe(1);
    expect(key).toMatch(/^k-[0-9a-f]{32}$/);
    expect(key).toMatch(ACCEPTED);
  });

  it("gives a different key every time with the real generator", () => {
    const keys = new Set(Array.from({ length: 200 }, () => newIdempotencyKey()));
    expect(keys.size).toBe(200);
    for (const k of keys) expect(k).toMatch(ACCEPTED);
  });

  it("still produces an acceptable key where there is no Web Crypto at all", () => {
    expect(newIdempotencyKey({})).toMatch(ACCEPTED);
  });
});
