import { describe, it, expect } from 'vitest';
import { isKenyanMobileLocal, kenyanLocalDigits } from './phone';

describe('kenyanLocalDigits', () => {
  it.each([
    ['712345678', '712345678'],
    ['0712345678', '712345678'],
    ['0712 345 678', '712345678'],
    ['254712345678', '712345678'],
    ['+254712345678', '712345678'],
    ['+254 (712) 345-678', '712345678'],
    ['110123456', '110123456'],
    ['', ''],
  ])('%s → %s', (raw, expected) => {
    expect(kenyanLocalDigits(raw)).toBe(expected);
  });

  it('does not strip a 254 that is simply the start of a short number being typed', () => {
    expect(kenyanLocalDigits('2547')).toBe('2547');
  });
});

describe('isKenyanMobileLocal', () => {
  it('accepts 9 digits starting 7 or 1 only', () => {
    expect(isKenyanMobileLocal('712345678')).toBe(true);
    expect(isKenyanMobileLocal('110123456')).toBe(true);
    for (const bad of ['71234567', '7123456789', '254712345', '212345678', '', '71234567a']) {
      expect(isKenyanMobileLocal(bad), bad).toBe(false);
    }
  });
});
