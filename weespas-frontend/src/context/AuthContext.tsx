import React, { createContext, useContext, useState, useEffect, useCallback, useRef } from 'react';
import { flushSync } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import type {
  User,
  AuthState,
  LoginCredentials,
  OtpPayload,
  RegisterCredentials,
  CodeSentInfo,
  OtpSignInResult,
  RegistrationPending,
} from '../types/auth';
import { AuthError, networkError, parseAuthError } from '../api/authErrors';
import { setDownstreamRenewer } from '../api/config';
import { getCommerceSession, type CommerceSession } from '../api/commerce';
import { sessionIdOf } from '../api/auth';

const TOKEN_KEY = 'weespas_token';
const USER_KEY = 'weespas_user';

interface AuthContextValue extends AuthState {
  /** Password sign-in resolves to nothing (session stored). Phone sign-in resolves to the
   *  "code sent" info — the code itself is never part of any response. */
  login: (credentials: LoginCredentials) => Promise<CodeSentInfo | void>;
  /** Step 1 of sign-up. Creates NO session: the account exists only after `verifyRegistration`. */
  register: (credentials: RegisterCredentials) => Promise<RegistrationPending>;
  /** Step 2 of sign-up: the code sent to the phone creates the account and signs in. */
  verifyRegistration: (registrationId: string, otp: string) => Promise<void>;
  resendRegistrationCode: (registrationId: string) => Promise<CodeSentInfo>;
  verifyOtp: (payload: OtpPayload) => Promise<OtpSignInResult>;
  resendOtp: (phone: string) => Promise<CodeSentInfo>;
  loginWithGoogle: () => Promise<void>;
  loginWithApple: () => Promise<void>;
  logout: () => void;
  /** Replace this device's token after the server revoked the old one (phone change,
   *  password change, "sign out other devices") and handed back a fresh one. Same
   *  identity, so the query cache is kept. */
  adoptToken: (token: string, user?: User) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000/api/v1';

// Cached downstream (commerce) tokens. Keyed under this prefix by hooks/useCommerceSession.
const COMMERCE_SESSION_KEY = ['commerce', 'session'] as const;
// After a downstream token was re-minted because commerce refused it, a refusal of the FRESH
// token within this window is not answered with another re-mint (that would only repeat the
// same request forever); the error is shown instead.
const DOWNSTREAM_RENEW_COOLDOWN_MS = 15_000;

// How many times the stored session is re-checked when the server can't be reached at all
// (flaky mobile network), and how long to wait before each retry.
const RESTORE_RETRY_DELAYS_MS = [800, 2000];

function readStoredToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

function clearStoredSession() {
  try {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
  } catch {
    /* storage unavailable — nothing to clear */
  }
}

/** A response only counts as a sign-in if it carries BOTH a token and a user. */
function requireSession(data: any): { token: string; user: User } {
  if (!data || typeof data.token !== 'string' || !data.token || !data.user || !data.user.id) {
    throw new AuthError('Sign-in failed. Please try again.', { status: 200, code: 'unknown' });
  }
  return { token: data.token, user: data.user as User };
}

async function postJson(path: string, body: unknown, fallback: string): Promise<any> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'include',
      body: JSON.stringify(body),
    });
  } catch {
    throw networkError();
  }
  if (!res.ok) {
    throw await parseAuthError(res, fallback);
  }
  return res.json();
}

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  // React Query cache holds per-user data (useMe, saved searches, dismissals,
  // sessions, …). On any identity transition — logout, or login as a
  // different user — we wipe it in one O(1) call so a previous user's data
  // can't bleed into the new session through `initialData` / stale cache.
  // Keeping this concern centralized in AuthContext means hook authors don't
  // have to remember to namespace every queryKey by user.id.
  const queryClient = useQueryClient();

  const [user, setUser] = useState<User | null>(null);
  // The stored token is used for requests straight away (the server judges every call), but the
  // USER — and therefore `isAuthenticated`, roles and every page guard — comes only from the
  // server's answer to /auth/me, never from what localStorage claims.
  const [token, setToken] = useState<string | null>(() => readStoredToken());
  const [isRestoring, setIsRestoring] = useState<boolean>(() => !!readStoredToken());
  const [isLoading, setIsLoading] = useState<boolean>(() => !!readStoredToken());
  // Counts in-flight auth calls so overlapping ones can't flip isLoading off early.
  const pending = useRef(0);

  // Confirm a stored session with the backend before anything treats the visitor as signed in.
  //
  // This used to seed `user` from localStorage immediately "so the UI doesn't flash" and keep
  // that cached user whenever the check failed to complete. Page guards read `user.role`, so a
  // stale or hand-edited stored user (say role "admin" on a deactivated account) rendered
  // protected screens until — or, with the API unreachable, regardless of — the server's answer.
  useEffect(() => {
    const savedToken = readStoredToken();
    if (!savedToken) {
      clearStoredSession();
      setIsRestoring(false);
      setIsLoading(false);
      return;
    }

    let cancelled = false;

    const check = async (attempt: number): Promise<void> => {
      let res: Response | null = null;
      try {
        res = await fetch(`${API_BASE}/auth/me`, {
          headers: { Authorization: `Bearer ${savedToken}` },
          credentials: 'include',
        });
      } catch {
        res = null;
      }
      if (cancelled) return;

      if (res && res.ok) {
        const freshUser = (await res.json()) as User;
        if (cancelled) return;
        // Server-confirmed identity (role may have changed since last visit).
        localStorage.setItem(USER_KEY, JSON.stringify(freshUser));
        setUser(freshUser);
        return;
      }

      if (res && (res.status === 401 || res.status === 403)) {
        // The server rejected the session: expired/invalid token, deactivated account, or an
        // account whose phone was never verified. The stored session is dead — drop it.
        clearStoredSession();
        setToken(null);
        setUser(null);
        return;
      }

      // Unreachable server or a 5xx: we don't know. Retry briefly, then continue SIGNED OUT for
      // this page load — but leave the stored token alone so the next load can try again
      // (one bad connection must not cost someone their session).
      if (attempt < RESTORE_RETRY_DELAYS_MS.length) {
        await new Promise((resolve) => setTimeout(resolve, RESTORE_RETRY_DELAYS_MS[attempt]));
        if (cancelled) return;
        return check(attempt + 1);
      }
      setToken(null);
      setUser(null);
    };

    check(0).finally(() => {
      if (cancelled) return;
      setIsRestoring(false);
      setIsLoading(false);
    });

    return () => {
      cancelled = true;
    };
  }, []);

  const persistSession = useCallback(
    (newToken: string, newUser: User) => {
      // If we're switching identities (different user id, or stale cache from
      // a previous session), wipe the React Query cache before seeding the
      // new user so no `initialData` path serves the prior user's data.
      const prevId = user?.id ?? null;
      if (prevId !== newUser.id) {
        queryClient.clear();
      }
      localStorage.setItem(TOKEN_KEY, newToken);
      localStorage.setItem(USER_KEY, JSON.stringify(newUser));
      setToken(newToken);
      setUser(newUser);
    },
    [queryClient, user?.id],
  );

  const adoptToken = useCallback(
    (newToken: string, newUser?: User) => {
      // The revocation that produced this token ended every downstream token minted before
      // it (commerce / InSAR check the shared account epoch). Drop the cached commerce token
      // so the next commerce call mints a fresh one with the NEW Weespas token, instead of
      // presenting a revoked one. Same identity, so the rest of the cache stays.
      queryClient.removeQueries({ queryKey: COMMERCE_SESSION_KEY });
      localStorage.setItem(TOKEN_KEY, newToken);
      setToken(newToken);
      if (newUser) {
        localStorage.setItem(USER_KEY, JSON.stringify(newUser));
        setUser(newUser);
      }
    },
    [queryClient],
  );

  // Commerce refused a token (api/commerce.ts asks this before re-sending the request once).
  // The Weespas session is not touched: the commerce token is re-minted from the CURRENT Weespas
  // token — if the Weespas session itself has been revoked, that mint gets a Weespas 401 and the
  // normal sign-out path runs (api/config.ts handleSessionExpired).
  //  * an already-REPLACED token was refused (a request in flight across a renewal or a
  //    credential change) → answer with the current token, no mint;
  //  * the current token was refused → one shared re-mint (concurrent refusals wait for it), at
  //    most once per cooldown — a fresh token refused again gets no new mint (no loop).
  const tokenRef = useRef(token);
  tokenRef.current = token;
  const userIdRef = useRef(user?.id ?? null);
  userIdRef.current = user?.id ?? null;
  const lastDownstreamRenewal = useRef(0);
  const downstreamRenewal = useRef<Promise<string | null> | null>(null);
  useEffect(
    () =>
      setDownstreamRenewer(async (_service, rejected) => {
        const weespas = tokenRef.current;
        if (!weespas) return null;
        const key = [...COMMERCE_SESSION_KEY, userIdRef.current ?? 'anon', weespas];
        const cached = queryClient.getQueryData<CommerceSession>(key)?.token;
        if (cached && rejected && cached !== rejected) return cached;
        if (downstreamRenewal.current) return downstreamRenewal.current;
        if (Date.now() - lastDownstreamRenewal.current < DOWNSTREAM_RENEW_COOLDOWN_MS) return null;
        lastDownstreamRenewal.current = Date.now();
        downstreamRenewal.current = getCommerceSession(weespas)
          .then((session) => {
            queryClient.setQueryData(key, session);   // every commerce hook moves to it
            return session.token;
          })
          .catch(() => null)
          .finally(() => {
            downstreamRenewal.current = null;
          });
        return downstreamRenewal.current;
      }),
    [queryClient],
  );

  /** Run an auth call with the shared loading flag held for its whole duration. */
  const withLoading = useCallback(async <T,>(fn: () => Promise<T>): Promise<T> => {
    pending.current += 1;
    setIsLoading(true);
    try {
      return await fn();
    } finally {
      pending.current -= 1;
      if (pending.current === 0) setIsLoading(false);
    }
  }, []);

  const login = useCallback(
    (credentials: LoginCredentials): Promise<CodeSentInfo | void> =>
      withLoading(async () => {
        const data = await postJson('/auth/login', credentials, 'Sign-in failed. Please try again.');
        if (data.otp_sent) {
          return data as CodeSentInfo;
        }
        // Anything that isn't a full session is not a sign-in.
        const session = requireSession(data);
        persistSession(session.token, session.user);
      }),
    [persistSession, withLoading],
  );

  const register = useCallback(
    (credentials: RegisterCredentials): Promise<RegistrationPending> =>
      withLoading(async () => {
        const data = await postJson(
          '/auth/register',
          credentials,
          'Registration failed. Please try again.',
        );
        if (!data.registration_id) {
          throw new AuthError('Registration failed. Please try again.', { status: 200, code: 'unknown' });
        }
        // Deliberately NO persistSession here: nothing exists server-side until the code is verified.
        return data as RegistrationPending;
      }),
    [withLoading],
  );

  const verifyRegistration = useCallback(
    (registrationId: string, otp: string): Promise<void> =>
      withLoading(async () => {
        const data = await postJson(
          '/auth/register/verify',
          { registration_id: registrationId, otp },
          "We couldn't verify that code. Please try again.",
        );
        const session = requireSession(data);
        persistSession(session.token, session.user);
      }),
    [persistSession, withLoading],
  );

  const resendRegistrationCode = useCallback(
    (registrationId: string): Promise<CodeSentInfo> =>
      withLoading(async () =>
        (await postJson(
          '/auth/register/resend',
          { registration_id: registrationId },
          "We couldn't send a new code. Please try again.",
        )) as CodeSentInfo,
      ),
    [withLoading],
  );

  const verifyOtp = useCallback(
    (payload: OtpPayload): Promise<OtpSignInResult> =>
      withLoading(async () => {
        const data = await postJson(
          '/auth/verify-otp',
          payload,
          "We couldn't verify that code. Please try again.",
        );
        const session = requireSession(data);
        persistSession(session.token, session.user);
        return { passwordCleared: data.password_cleared === true };
      }),
    [persistSession, withLoading],
  );

  const resendOtp = useCallback(
    (phone: string): Promise<CodeSentInfo> =>
      withLoading(async () =>
        (await postJson(
          '/auth/resend-otp',
          { phone },
          "We couldn't send a new code. Please try again.",
        )) as CodeSentInfo,
      ),
    [withLoading],
  );

  const loginWithGoogle = useCallback(async () => {
    // Placeholder — will redirect to Google OAuth when backend supports it
    window.open(`${API_BASE}/auth/google`, '_self');
  }, []);

  const loginWithApple = useCallback(async () => {
    // Placeholder — will redirect to Apple OAuth when backend supports it
    window.open(`${API_BASE}/auth/apple`, '_self');
  }, []);

  const logout = useCallback(() => {
    // End THIS device's session on the server too, so the token being dropped here (and the
    // commerce / InSAR tokens minted from it) stop working everywhere — not just in this tab.
    // Best-effort and fire-and-forget: signing out locally never waits on the network.
    // `keepalive` lets it finish if the page navigates away straight after.
    const current = readStoredToken();
    const sid = sessionIdOf(current);
    clearStoredSession();
    // Signed out IN THE UI FIRST, synchronously: every protected page re-renders signed-out and
    // unmounts here, before anything below. Order matters. Clearing the query cache while such a
    // page was still mounted let an effect it had already committed (react-query's
    // observer.setOptions) run right after the clear, find the cache empty, build a NEW query and
    // fetch it with the token being revoked — measured: 1 sign-out in 25 under load sent a staff
    // request after the revocation (StaffPage.test.tsx / StatsPage.test.tsx pin the order).
    flushSync(() => {
      setToken(null);
      setUser(null);
    });
    if (current && sid) {
      void fetch(`${API_BASE}/me/sessions/${encodeURIComponent(sid)}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${current}` },
        credentials: 'include',
        keepalive: true,
      }).catch(() => undefined);
    }
    // Drop every cached query so the next user's session starts cold.
    // `clear()` cancels in-flight requests too, which prevents a late
    // response from the previous token from repopulating `['auth', 'me']`.
    queryClient.clear();
  }, [queryClient]);

  return (
    <AuthContext.Provider
      value={{
        user,
        token,
        isAuthenticated: !!token && !!user,
        isLoading,
        isRestoring,
        login,
        register,
        verifyRegistration,
        resendRegistrationCode,
        verifyOtp,
        resendOtp,
        loginWithGoogle,
        loginWithApple,
        logout,
        adoptToken,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = (): AuthContextValue => {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider');
  return ctx;
};
