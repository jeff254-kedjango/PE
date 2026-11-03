// Kenyan phone entry for the sign-in / sign-up forms, which show a fixed "+254" prefix and
// collect the rest. People type or paste the number in several shapes — "712 345 678",
// "0712 345 678", "254712345678", "+254 712 345 678" — and all of them must end up as the same
// nine digits. (A paste of the full international form used to be truncated by the field and
// silently sent as a DIFFERENT number.)

/** Digits the user means after the +254 prefix. Tolerates a leading 0 or a repeated 254. */
export function kenyanLocalDigits(raw: string): string {
  let digits = raw.replace(/\D/g, '');
  if (digits.length >= 12 && digits.startsWith('254')) digits = digits.slice(3);
  if (digits.startsWith('0')) digits = digits.slice(1);
  return digits;
}

/** A complete Kenyan mobile number without the country code: 9 digits starting 7 or 1. */
export function isKenyanMobileLocal(local: string): boolean {
  return /^[17]\d{8}$/.test(local);
}

/** Room for "+254 712 345 678" with separators; the value itself is validated, not the length. */
export const PHONE_INPUT_MAX_LENGTH = 20;
