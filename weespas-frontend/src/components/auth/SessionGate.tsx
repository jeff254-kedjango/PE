import React from 'react';
import { useAuth } from '../../context/AuthContext';

interface SessionGateProps {
  /** Shown while a stored session is still being confirmed with the server. */
  fallback: React.ReactNode;
  children: React.ReactNode;
}

/**
 * Holds a signed-in-only page until the server has confirmed (or rejected) the stored session.
 *
 * The pages gate themselves on `useAuth()` — some by redirecting. Without this wrapper a reload
 * of e.g. /admin would evaluate that guard before the session check has answered, and either
 * bounce a legitimate admin away or (the old behaviour) trust whatever role localStorage held.
 * This renders nothing protected until there IS an answer; the page's own guard then decides
 * with server-confirmed state. It is a rendering convenience, not the security boundary: every
 * protected API call is authorised by the backend.
 */
const SessionGate: React.FC<SessionGateProps> = ({ fallback, children }) => {
  const { isRestoring } = useAuth();
  return <>{isRestoring ? fallback : children}</>;
};

export default SessionGate;
