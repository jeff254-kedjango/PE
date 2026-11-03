// Auth types for Weespas

// Primary roles live in the native `role` column; the relationship roles
// (professional / property_owner / tenant / authority) arrive in `roles[]`
// from the backend's multi-role table. Both are surfaced as UserRole here.
export type UserRole =
  | 'user'
  | 'agent'
  | 'staff'
  | 'admin'
  | 'professional'
  | 'property_owner'
  | 'tenant'
  | 'authority';

export interface User {
  id: string;
  name: string;
  email: string;
  phone: string;
  avatar?: string;
  role?: UserRole;
  roles?: UserRole[];
  agent_id?: string | null;
  is_public_profile?: boolean;
  // True once the phone number has been proven with a one-time code. The API refuses a session
  // to an unverified account, so any signed-in user has this set.
  phone_verified?: boolean;
  // Phase 6 — notification prefs
  notify_inquiries_sms?: boolean;
  notify_inquiries_email?: boolean;
  notify_digest_email?: boolean;
  notify_push?: boolean;
  // Phase 8 — search defaults
  default_radius_km?: number | null;
  preferred_listing_type?: 'rent' | 'sale' | null;
  language?: 'en' | 'sw' | null;
  // Agent bio — sourced from agents.bio when agent_id is set; null otherwise.
  // Backend populates this in GET/PATCH /auth/me via a scalar query that runs
  // only for agents, so non-agents pay zero extra DB cost.
  bio?: string | null;
  created_at: string;
}

export interface AuthState {
  user: User | null;
  token: string | null;
  /** True only once the SERVER has confirmed the session (never from stored state alone). */
  isAuthenticated: boolean;
  isLoading: boolean;
  /** A stored session is being checked with the server; protected pages must wait. */
  isRestoring: boolean;
}

/** Answer to "send me a code". Never contains the code. */
export interface CodeSentInfo {
  otp_sent: boolean;
  message: string;
  /** Seconds the code stays valid. */
  expires_in: number;
  /** Seconds before another code may be requested. */
  resend_after: number;
}

/** Answer to starting a sign-up: no account exists yet; keep `registration_id` for the verify step. */
export interface RegistrationPending {
  verification_required: boolean;
  registration_id: string;
  phone_hint: string;
  message: string;
  expires_in: number;
  resend_after: number;
}

export type LoginMethod = 'phone' | 'email';

export interface LoginCredentials {
  email?: string;
  password?: string;
  phone?: string;
}

export interface OtpPayload {
  phone: string;
  otp: string;
  /** Optional: the account's password, when it was just entered on the password tab. Only used
   *  by the server the first time an older account verifies its phone (keeps that password). */
  password?: string;
}

/** What a completed phone-code sign-in reports back to the page. */
export interface OtpSignInResult {
  /** The server removed the account's password (first verification of an older account that
   *  did not also prove its password). The user signs in with their phone from now on. */
  passwordCleared: boolean;
}

export interface RegisterCredentials {
  name: string;
  email: string;
  phone: string;
  password: string;
}
