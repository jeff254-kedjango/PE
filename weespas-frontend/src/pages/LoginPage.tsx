import React, { useId, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import Icon from '../components/ui/Icon';
import type { LoginMethod } from '../types/auth';
import PageMeta from '../components/ui/PageMeta';
import CodeEntryForm from '../components/auth/CodeEntryForm';
import { AuthError, authErrorMessage } from '../api/authErrors';
import { PHONE_INPUT_MAX_LENGTH, isKenyanMobileLocal, kenyanLocalDigits } from '../utils/phone';
import { useAfterAuthRedirect } from '../hooks/useAfterAuthRedirect';
import './LoginPage.css';

interface CodeStep {
  /** Bumped on every (re)send so the code form remounts with fresh timers. */
  key: number;
  expiresIn: number;
  resendAfter: number;
}

const LoginPage: React.FC = () => {
  const { search } = useLocation();
  const { login, verifyOtp, resendOtp, loginWithGoogle, loginWithApple, isLoading } = useAuth();
  const { toast } = useToast();

  // After a successful sign-in: home page normally, or open InSAR deep-linked when the
  // user arrived via ?next=insar (InSAR is free but login-required — see api/insar.ts).
  const goAfterLogin = useAfterAuthRedirect();

  const [method, setMethod] = useState<LoginMethod>('phone');
  const [phone, setPhone] = useState('');
  const [codeStep, setCodeStep] = useState<CodeStep | null>(null);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [retryAfter, setRetryAfter] = useState<number | undefined>(undefined);
  const [showPassword, setShowPassword] = useState(false);
  const [phoneInvalid, setPhoneInvalid] = useState(false);
  // Which of this page's own requests is in flight (drives the button label; `isLoading` from
  // the auth context is also true while a stored session is being checked on page load).
  const [pending, setPending] = useState<'code' | 'password' | null>(null);
  // Guards a double submit that lands before `isLoading` has re-rendered the disabled button.
  const submitting = useRef(false);
  // The password just proven on the Email tab for an account that still has to verify its
  // phone. Sent WITH the code so the server keeps that password (see verify-otp); held in a
  // ref for this page visit only — never in state that renders, never in storage.
  const provenPassword = useRef<string | null>(null);
  const ids = useId();
  const errorId = `${ids}-error`;

  const phoneLocal = kenyanLocalDigits(phone);
  const fullPhone = `+254${phoneLocal}`;

  const showFailure = (err: unknown, fallback: string) => {
    setError(authErrorMessage(err, fallback));
    setRetryAfter(err instanceof AuthError ? err.retryAfter : undefined);
  };

  const handleSendCode = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submitting.current) return;
    setError('');
    setRetryAfter(undefined);

    if (!isKenyanMobileLocal(phoneLocal)) {
      setPhoneInvalid(true);
      setError('Enter a valid phone number, for example 712 345 678.');
      return;
    }
    setPhoneInvalid(false);

    submitting.current = true;
    setPending('code');
    try {
      const result = await login({ phone: fullPhone });
      if (result?.otp_sent) {
        setNotice('');
        setCodeStep({ key: Date.now(), expiresIn: result.expires_in, resendAfter: result.resend_after });
      }
    } catch (err) {
      showFailure(err, "We couldn't send a code. Please try again.");
    } finally {
      submitting.current = false;
      setPending(null);
    }
  };

  const handleVerifyCode = async (code: string) => {
    setError('');
    setRetryAfter(undefined);
    let result;
    try {
      result = await verifyOtp(
        provenPassword.current
          ? { phone: fullPhone, otp: code, password: provenPassword.current }
          : { phone: fullPhone, otp: code },
      );
    } catch (err) {
      showFailure(err, "We couldn't verify that code. Please try again.");
      throw err;
    }
    provenPassword.current = null;
    if (result.passwordCleared) {
      toast.info(
        'Phone verified. For your security your old password was removed — sign in with your phone number from now on.',
        12000,
      );
    } else {
      toast.success('Login successful');
    }
    await goAfterLogin();
  };

  const handleResendCode = async () => {
    setError('');
    setRetryAfter(undefined);
    try {
      const result = await resendOtp(fullPhone);
      return { expiresIn: result.expires_in, resendAfter: result.resend_after };
    } catch (err) {
      showFailure(err, "We couldn't send a new code. Please try again.");
      throw err;
    }
  };

  const handleEmailLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submitting.current) return;
    setError('');
    setNotice('');

    if (!email || !password) {
      setError('Enter your email and password.');
      return;
    }

    submitting.current = true;
    setPending('password');
    try {
      await login({ email, password });
    } catch (err) {
      if (err instanceof AuthError && err.code === 'phone_verification_required') {
        // The password was right, but this account has never proven its phone number. No
        // session was issued; signing in with a phone code verifies the number and signs in.
        // Keep the proven password for that one request so the account keeps it.
        provenPassword.current = password;
        setMethod('phone');
        setCodeStep(null);
        setPassword('');
        setNotice(
          `${err.message}${err.phoneHint ? ` Use the number ending ${err.phoneHint.slice(-3)}.` : ''}`,
        );
      } else {
        showFailure(err, 'Sign-in failed. Please try again.');
      }
      return;
    } finally {
      submitting.current = false;
      setPending(null);
    }
    toast.success('Login successful');
    await goAfterLogin();
  };

  const handleSocialLogin = async (provider: 'google' | 'apple') => {
    try {
      if (provider === 'google') await loginWithGoogle();
      else await loginWithApple();
    } catch (err) {
      setError(authErrorMessage(err, `${provider} login failed`));
    }
  };

  const switchMethod = (next: LoginMethod) => {
    setMethod(next);
    setError('');
    setNotice('');
    setRetryAfter(undefined);
    setCodeStep(null);
    setPhoneInvalid(false);
    provenPassword.current = null; // the user chose a method themselves: start clean
  };

  return (
    <div className="login-page">
      <PageMeta title="Sign In" description="Sign in to your Weespas account to save properties, contact agents, and more." />
      <div className="login-card">
        {/* Header */}
        <div className="login-header">
          <Link to="/" className="login-logo">weespas</Link>
          <h1>Welcome back</h1>
          <p>Sign in to save properties, contact agents, and more.</p>
        </div>

        {/* Method Toggle */}
        <div className="login-toggle" role="group" aria-label="Sign-in method">
          <button
            type="button"
            className={`login-toggle__btn ${method === 'phone' ? 'login-toggle__btn--active' : ''}`}
            aria-pressed={method === 'phone'}
            onClick={() => switchMethod('phone')}
          >
            <Icon name="phone" size={16} />
            Phone
          </button>
          <button
            type="button"
            className={`login-toggle__btn ${method === 'email' ? 'login-toggle__btn--active' : ''}`}
            aria-pressed={method === 'email'}
            onClick={() => switchMethod('email')}
          >
            <Icon name="user" size={16} />
            Email
          </button>
        </div>

        {/* Guidance that is not an error (e.g. "verify your phone to continue"). */}
        {notice && (
          <div className="login-notice" role="status">
            {notice}
          </div>
        )}

        {/* Error — the code step renders its own, next to the field it concerns. */}
        {error && !codeStep && (
          <div className="login-error" role="alert" id={errorId}>
            {error}
          </div>
        )}

        {/* Phone: ask for the number */}
        {method === 'phone' && !codeStep && (
          <form className="login-form" onSubmit={handleSendCode} noValidate>
            <div className="login-field">
              <label className="login-field__label" htmlFor={`${ids}-phone`}>Phone number</label>
              <div className="login-field__input-wrap">
                <span className="login-field__prefix" aria-hidden="true">+254</span>
                <input
                  type="tel"
                  id={`${ids}-phone`}
                  name="phone"
                  className="login-field__input login-field__input--prefixed"
                  placeholder="712 345 678"
                  value={phone}
                  onChange={(e) => {
                    setPhone(kenyanLocalDigits(e.target.value));
                    setPhoneInvalid(false);
                  }}
                  maxLength={PHONE_INPUT_MAX_LENGTH}
                  inputMode="numeric"
                  autoComplete="tel-national"
                  aria-invalid={phoneInvalid ? true : undefined}
                  aria-describedby={phoneInvalid ? errorId : undefined}
                  autoFocus
                />
              </div>
            </div>
            <button type="submit" className="login-submit" disabled={isLoading}>
              {pending === 'code' ? 'Sending…' : 'Send code'}
            </button>
          </form>
        )}

        {/* Phone: enter the code */}
        {method === 'phone' && codeStep && (
          <CodeEntryForm
            key={codeStep.key}
            sentTo={<>+254 {phoneLocal}</>}
            onVerify={handleVerifyCode}
            onResend={handleResendCode}
            expiresIn={codeStep.expiresIn}
            resendAfter={codeStep.resendAfter}
            busy={isLoading}
            error={error}
            retryAfter={retryAfter}
            submitLabel="Verify & sign in"
            busyLabel="Please wait…"
            onBack={() => {
              setCodeStep(null);
              setError('');
              setRetryAfter(undefined);
            }}
            backLabel="Use a different number"
          />
        )}
        {method === 'phone' && codeStep && (
          <p className="login-code-help">
            A code is only sent if this number has a Weespas account. No code?{' '}
            <Link to={`/register${search}`} className="login-footer__link">Create an account</Link> or
            contact support.
          </p>
        )}

        {/* Email + Password Flow */}
        {method === 'email' && (
          <form className="login-form" onSubmit={handleEmailLogin} noValidate>
            <div className="login-field">
              <label className="login-field__label" htmlFor={`${ids}-email`}>Email</label>
              <input
                type="email"
                id={`${ids}-email`}
                name="email"
                className="login-field__input"
                placeholder="you@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoComplete="email"
                autoFocus
              />
            </div>
            <div className="login-field">
              <label className="login-field__label" htmlFor={`${ids}-password`}>Password</label>
              <div className="login-field__input-wrap">
                <input
                  type={showPassword ? 'text' : 'password'}
                  id={`${ids}-password`}
                  name="password"
                  className="login-field__input"
                  placeholder="Enter your password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  autoComplete="current-password"
                />
                <button
                  type="button"
                  className="login-field__toggle"
                  onClick={() => setShowPassword(!showPassword)}
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                >
                  {showPassword ? 'Hide' : 'Show'}
                </button>
              </div>
            </div>
            <button type="submit" className="login-submit" disabled={isLoading}>
              {pending === 'password' ? 'Signing in…' : 'Sign In'}
            </button>
          </form>
        )}

        {/* Divider */}
        <div className="login-divider">
          <span>or continue with</span>
        </div>

        {/* Social Login */}
        <div className="login-social">
          <button
            type="button"
            className="login-social__btn login-social__btn--google"
            onClick={() => handleSocialLogin('google')}
          >
            <svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true">
              <path d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z" fill="#4285F4"/>
              <path d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" fill="#34A853"/>
              <path d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18A11.96 11.96 0 0 0 1 12c0 1.92.44 3.73 1.18 5.33z" fill="#FBBC05"/>
              <path d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" fill="#EA4335"/>
            </svg>
            Google
          </button>
          <button
            type="button"
            className="login-social__btn login-social__btn--apple"
            onClick={() => handleSocialLogin('apple')}
          >
            <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <path d="M17.05 20.28c-.98.95-2.05.88-3.08.4-1.09-.5-2.08-.48-3.24 0-1.44.62-2.2.44-3.06-.4C2.79 15.25 3.51 7.59 9.05 7.31c1.35.07 2.29.74 3.08.8 1.18-.24 2.31-.93 3.57-.84 1.51.12 2.65.72 3.4 1.8-3.12 1.87-2.38 5.98.48 7.13-.57 1.5-1.31 2.99-2.54 4.09zM12.03 7.25c-.15-2.23 1.66-4.07 3.74-4.25.32 2.32-2.12 4.53-3.74 4.25z"/>
            </svg>
            Apple
          </button>
        </div>

        {/* Sign up link */}
        <p className="login-footer">
          Don't have an account? <Link to={`/register${search}`} className="login-footer__link">Sign Up</Link>
        </p>
      </div>
    </div>
  );
};

export default LoginPage;
