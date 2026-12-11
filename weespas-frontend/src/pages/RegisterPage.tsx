import React, { useId, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import Icon from '../components/ui/Icon';
import PageMeta from '../components/ui/PageMeta';
import CodeEntryForm from '../components/auth/CodeEntryForm';
import { AuthError, authErrorMessage } from '../api/authErrors';
import { PHONE_INPUT_MAX_LENGTH, isKenyanMobileLocal, kenyanLocalDigits } from '../utils/phone';
import { useAfterAuthRedirect } from '../hooks/useAfterAuthRedirect';
import './RegisterPage.css';
import RadarLoader from '../components/ui/RadarLoader';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

interface VerifyStep {
  registrationId: string;
  phoneHint: string;
  expiresIn: number;
  resendAfter: number;
}

const RegisterPage: React.FC = () => {
  const { search } = useLocation();
  const {
    register, verifyRegistration, resendRegistrationCode,
    loginWithGoogle, loginWithApple, isLoading,
  } = useAuth();
  const { toast } = useToast();

  // Home page after sign-up, or resume into InSAR when arriving via ?next=insar.
  const goAfterRegister = useAfterAuthRedirect();

  const [name, setName] = useState('');
  const [phone, setPhone] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [agreedToTerms, setAgreedToTerms] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [generalError, setGeneralError] = useState('');
  const [showSignInLink, setShowSignInLink] = useState(false);
  // Sign-up is two steps. Until the code is verified NO account exists and nobody is signed in,
  // so this page neither stores a session nor navigates away after step one.
  const [verifyStep, setVerifyStep] = useState<VerifyStep | null>(null);
  const [verifyError, setVerifyError] = useState('');
  const [retryAfter, setRetryAfter] = useState<number | undefined>(undefined);
  const submitting = useRef(false);
  const ids = useId();

  const phoneLocal = kenyanLocalDigits(phone);

  const validate = (): boolean => {
    const newErrors: Record<string, string> = {};

    if (!name.trim()) {
      newErrors.name = 'Full name is required';
    }

    if (!isKenyanMobileLocal(phoneLocal)) {
      newErrors.phone = 'Enter a valid Kenyan phone number, for example 712 345 678';
    }

    if (!email.trim()) {
      newErrors.email = 'Email is required';
    } else if (!EMAIL_RE.test(email)) {
      newErrors.email = 'Enter a valid email address';
    }

    if (!password) {
      newErrors.password = 'Password is required';
    } else if (password.length < 8) {
      newErrors.password = 'Password must be at least 8 characters';
    }

    if (!agreedToTerms) {
      newErrors.terms = 'You must agree to the terms';
    }

    setErrors(newErrors);
    return Object.keys(newErrors).length === 0;
  };

  const isFormValid =
    name.trim() &&
    isKenyanMobileLocal(phoneLocal) &&
    EMAIL_RE.test(email) &&
    password.length >= 8 &&
    agreedToTerms;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submitting.current) return;
    setGeneralError('');
    setShowSignInLink(false);

    if (!validate()) return;

    submitting.current = true;
    try {
      const pending = await register({
        name: name.trim(),
        phone: `+254${phoneLocal}`,
        email: email.trim(),
        password,
      });
      setVerifyError('');
      setRetryAfter(undefined);
      setVerifyStep({
        registrationId: pending.registration_id,
        phoneHint: pending.phone_hint,
        expiresIn: pending.expires_in,
        resendAfter: pending.resend_after,
      });
    } catch (err) {
      setGeneralError(authErrorMessage(err, 'Registration failed. Please try again.'));
      setShowSignInLink(err instanceof AuthError && err.code === 'registration_unavailable');
    } finally {
      submitting.current = false;
    }
  };

  /** The parked sign-up is gone (expired, or already used): back to the form, details intact. */
  const restartFromForm = (message: string) => {
    setVerifyStep(null);
    setVerifyError('');
    setRetryAfter(undefined);
    setGeneralError(message);
  };

  const handleVerify = async (code: string) => {
    if (!verifyStep) return;
    setVerifyError('');
    setRetryAfter(undefined);
    try {
      await verifyRegistration(verifyStep.registrationId, code);
    } catch (err) {
      if (err instanceof AuthError && err.code === 'registration_expired') {
        restartFromForm(`${err.message} Your details are still filled in below.`);
        return;
      }
      if (err instanceof AuthError && err.code === 'registration_unavailable') {
        restartFromForm(err.message);
        setShowSignInLink(true);
        return;
      }
      setVerifyError(authErrorMessage(err, "We couldn't verify that code. Please try again."));
      setRetryAfter(err instanceof AuthError ? err.retryAfter : undefined);
      throw err;
    }
    toast.success('Account created!');
    await goAfterRegister();
  };

  const handleResend = async () => {
    if (!verifyStep) return;
    setVerifyError('');
    setRetryAfter(undefined);
    try {
      const result = await resendRegistrationCode(verifyStep.registrationId);
      return { expiresIn: result.expires_in, resendAfter: result.resend_after };
    } catch (err) {
      if (err instanceof AuthError && err.code === 'registration_expired') {
        restartFromForm(`${err.message} Your details are still filled in below.`);
        return;
      }
      setVerifyError(authErrorMessage(err, "We couldn't send a new code. Please try again."));
      setRetryAfter(err instanceof AuthError ? err.retryAfter : undefined);
      throw err;
    }
  };

  const handleSocialLogin = async (provider: 'google' | 'apple') => {
    try {
      if (provider === 'google') await loginWithGoogle();
      else await loginWithApple();
    } catch (err) {
      setGeneralError(authErrorMessage(err, `${provider} sign up failed`));
    }
  };

  if (verifyStep) {
    return (
      <div className="register-page">
        <PageMeta title="Verify your phone" description="Enter the code we sent to your phone to finish creating your Weespas account." />
        <div className="register-card">
          <div className="register-header">
            <Link to="/" className="register-logo">weespas</Link>
            <h1>Verify your phone</h1>
            <p>One last step — your account is created once your number is confirmed.</p>
          </div>
          <CodeEntryForm
            key={verifyStep.registrationId}
            sentTo={verifyStep.phoneHint}
            onVerify={handleVerify}
            onResend={handleResend}
            expiresIn={verifyStep.expiresIn}
            resendAfter={verifyStep.resendAfter}
            busy={isLoading}
            error={verifyError}
            retryAfter={retryAfter}
            submitLabel="Verify & create account"
            busyLabel="Please wait…"
            onBack={() => {
              setVerifyStep(null);
              setVerifyError('');
              setRetryAfter(undefined);
            }}
            backLabel="Edit my details"
          />
        </div>
      </div>
    );
  }

  return (
    <div className="register-page">
      <PageMeta title="Create Account" description="Join Weespas to find your perfect property in Kenya. Browse listings, save favorites, and connect with agents." />
      <div className="register-card">
        {/* Header */}
        <div className="register-header">
          <Link to="/" className="register-logo">weespas</Link>
          <h1>Create your account</h1>
          <p>Join thousands of Kenyans finding their perfect home.</p>
        </div>

        {/* General Error */}
        {generalError && (
          <div className="register-error" role="alert">
            {generalError}
            {showSignInLink && (
              <>
                {' '}
                <Link to={`/login${search}`} className="register-footer__link">Sign in</Link>
              </>
            )}
          </div>
        )}

        {/* Registration Form */}
        <form className="register-form" onSubmit={handleSubmit} noValidate>
          {/* Full Name */}
          <div className="register-field">
            <label className="register-field__label" htmlFor={`${ids}-name`}>Full Name</label>
            <div className="register-field__input-wrap">
              <Icon name="user" size={18} />
              <input
                type="text"
                className={`register-field__input register-field__input--icon ${errors.name ? 'register-field__input--error' : ''}`}
                placeholder="John Kamau"
                id={`${ids}-name`}
                name="name"
                autoComplete="name"
                aria-invalid={errors.name ? true : undefined}
                aria-describedby={errors.name ? `${ids}-name-error` : undefined}
                value={name}
                onChange={(e) => { setName(e.target.value); setErrors((prev) => ({ ...prev, name: '' })); }}
                autoFocus
              />
            </div>
            {errors.name && <span className="register-field__error" id={`${ids}-name-error`} role="alert">{errors.name}</span>}
          </div>

          {/* Phone Number */}
          <div className="register-field">
            <label className="register-field__label" htmlFor={`${ids}-phone`}>Phone Number</label>
            <div className="register-field__input-wrap">
              <span className="register-field__prefix" aria-hidden="true">+254</span>
              <input
                type="tel"
                className={`register-field__input register-field__input--prefixed ${errors.phone ? 'register-field__input--error' : ''}`}
                placeholder="712 345 678"
                value={phone}
                onChange={(e) => { setPhone(kenyanLocalDigits(e.target.value)); setErrors((prev) => ({ ...prev, phone: '' })); }}
                maxLength={PHONE_INPUT_MAX_LENGTH}
                inputMode="numeric"
                id={`${ids}-phone`}
                name="phone"
                autoComplete="tel-national"
                aria-invalid={errors.phone ? true : undefined}
                aria-describedby={errors.phone ? `${ids}-phone-error` : undefined}
              />
            </div>
            {errors.phone && <span className="register-field__error" id={`${ids}-phone-error`} role="alert">{errors.phone}</span>}
          </div>

          {/* Email */}
          <div className="register-field">
            <label className="register-field__label" htmlFor={`${ids}-email`}>Email</label>
            <input
              type="email"
              className={`register-field__input ${errors.email ? 'register-field__input--error' : ''}`}
              placeholder="you@example.com"
              id={`${ids}-email`}
              name="email"
              autoComplete="email"
              aria-invalid={errors.email ? true : undefined}
              aria-describedby={errors.email ? `${ids}-email-error` : undefined}
              value={email}
              onChange={(e) => { setEmail(e.target.value); setErrors((prev) => ({ ...prev, email: '' })); }}
            />
            {errors.email && <span className="register-field__error" id={`${ids}-email-error`} role="alert">{errors.email}</span>}
          </div>

          {/* Password */}
          <div className="register-field">
            <label className="register-field__label" htmlFor={`${ids}-password`}>Password</label>
            <div className="register-field__input-wrap">
              <input
                type={showPassword ? 'text' : 'password'}
                className={`register-field__input ${errors.password ? 'register-field__input--error' : ''}`}
                placeholder="At least 8 characters"
                id={`${ids}-password`}
                name="password"
                autoComplete="new-password"
                aria-invalid={errors.password ? true : undefined}
                aria-describedby={errors.password ? `${ids}-password-error` : undefined}
                value={password}
                onChange={(e) => { setPassword(e.target.value); setErrors((prev) => ({ ...prev, password: '' })); }}
              />
              <button
                type="button"
                className="register-field__toggle"
                onClick={() => setShowPassword(!showPassword)}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
              >
                {showPassword ? 'Hide' : 'Show'}
              </button>
            </div>
            {errors.password && <span className="register-field__error" id={`${ids}-password-error`} role="alert">{errors.password}</span>}
            {password && password.length >= 8 && (
              <span className="register-field__hint register-field__hint--valid">Strong enough</span>
            )}
          </div>

          {/* Terms & Conditions */}
          <label className={`register-terms ${errors.terms ? 'register-terms--error' : ''}`}>
            <input
              type="checkbox"
              className="register-terms__checkbox"
              checked={agreedToTerms}
              aria-invalid={errors.terms ? true : undefined}
              aria-describedby={errors.terms ? `${ids}-terms-error` : undefined}
              onChange={(e) => { setAgreedToTerms(e.target.checked); setErrors((prev) => ({ ...prev, terms: '' })); }}
            />
            <span className="register-terms__text">
              I agree to the <a href="/terms" className="register-terms__link">Terms of Service</a> and <a href="/privacy" className="register-terms__link">Privacy Policy</a>
            </span>
          </label>
          {errors.terms && <span className="register-field__error" id={`${ids}-terms-error`} role="alert">{errors.terms}</span>}

          {/* Submit */}
          <button type="submit" className="register-submit" disabled={!isFormValid || isLoading}>
            {isLoading ? (
              <span className="register-submit__loading">
                <RadarLoader size="xs" tone="current" decorative inline className="radar-loader--flush" />
                Sending code…
              </span>
            ) : (
              'Create Account'
            )}
          </button>
        </form>

        {/* Divider */}
        <div className="register-divider">
          <span>or sign up with</span>
        </div>

        {/* Social Login */}
        <div className="register-social">
          <button
            type="button"
            className="register-social__btn register-social__btn--google"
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
            className="register-social__btn register-social__btn--apple"
            onClick={() => handleSocialLogin('apple')}
          >
            <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <path d="M17.05 20.28c-.98.95-2.05.88-3.08.4-1.09-.5-2.08-.48-3.24 0-1.44.62-2.2.44-3.06-.4C2.79 15.25 3.51 7.59 9.05 7.31c1.35.07 2.29.74 3.08.8 1.18-.24 2.31-.93 3.57-.84 1.51.12 2.65.72 3.4 1.8-3.12 1.87-2.38 5.98.48 7.13-.57 1.5-1.31 2.99-2.54 4.09zM12.03 7.25c-.15-2.23 1.66-4.07 3.74-4.25.32 2.32-2.12 4.53-3.74 4.25z"/>
            </svg>
            Apple
          </button>
        </div>

        {/* Login link */}
        <p className="register-footer">
          Already have an account? <Link to={`/login${search}`} className="register-footer__link">Sign In</Link>
        </p>
      </div>
    </div>
  );
};

export default RegisterPage;
