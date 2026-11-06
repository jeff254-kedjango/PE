// A protected page exactly as App.tsx mounts it (SessionGate around it), plus a control that
// removes access through the REAL auth context (`logout()`) while the page stays mounted, and an
// error boundary that turns a render crash (e.g. a hook-order violation) into an assertion.
import React from 'react';
import SessionGate from '../components/auth/SessionGate';
import { useAuth } from '../context/AuthContext';

class CaptureErrors extends React.Component<{ errors: Error[]; children: React.ReactNode }, { failed: string | null }> {
  state = { failed: null as string | null };
  static getDerivedStateFromError(error: Error) {
    return { failed: error.message };
  }
  componentDidCatch(error: Error) {
    this.props.errors.push(error);
  }
  render() {
    return this.state.failed !== null ? <div role="alert">page crashed: {this.state.failed}</div> : this.props.children;
  }
}

const SignOut: React.FC = () => {
  const { logout } = useAuth();
  return <button type="button" onClick={logout}>Sign out (test)</button>;
};

const ProtectedPage: React.FC<{ errors: Error[]; children: React.ReactNode }> = ({ errors, children }) => (
  <CaptureErrors errors={errors}>
    <SignOut />
    <SessionGate fallback={<div role="status">Checking your session…</div>}>{children}</SessionGate>
  </CaptureErrors>
);

export default ProtectedPage;
