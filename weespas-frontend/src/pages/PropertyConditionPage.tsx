// PropertyConditionPage (/properties/:propertyId/condition) — M12 "Building condition and BIM": the
// property OWNER's submission and review journey for the building a listing is linked to.
//
// The page authorises nothing. The backend decides who owns the listing (403 otherwise), whether the
// listing is linked to a building (nothing is guessed when it is not) and what may be recorded; this
// screen shows its answers in its own words. Three things are always on screen and never softened:
//   * the disclaimer — a statement recorded here is not a professional certification;
//   * "Development data", when the building identity is a development identity;
//   * for every value: its evidence state, "Not verified" unless the server says verified, confidence
//     ("unknown" when none was stated — never a number), provenance or PROVENANCE MISSING, and every
//     conflicting live value.
import React from 'react';
import { Link, Navigate, useLocation, useParams } from 'react-router';
import { useAuth } from '../context/AuthContext';
import { hasRole } from '../utils/roles';
import PageMeta from '../components/ui/PageMeta';
import RadarLoader from '../components/ui/RadarLoader';
import Icon from '../components/ui/Icon';
import { usePropertyCondition, useRefreshCondition } from '../hooks/usePropertyCondition';
import type { ConditionApiError, ConditionLinked, InsarNotice } from '../api/propertyCondition';
import CurrentCondition from '../components/condition/CurrentCondition';
import ConditionSubmitForm from '../components/condition/ConditionSubmitForm';
import SubmissionsList from '../components/condition/SubmissionsList';
import BimSection from '../components/condition/BimSection';
import { FALLBACK_DISCLAIMER } from '../components/condition/conditionText';
import '../components/condition/condition.css';

type PageUser = NonNullable<ReturnType<typeof useAuth>['user']>;

/** The same roles the backend lets reach these routes at all (require_agent); ownership is the server's call. */
const mayOpen = (user: PageUser) => hasRole(user, 'agent') || hasRole(user, 'staff') || hasRole(user, 'admin');

/** The guard — as on the dashboard (StatsPage): it reads the session and nothing else, so no protected
 *  request starts for a visitor without access, and the screen unmounts when access ends. */
const PropertyConditionPage: React.FC = () => {
  const { user, token, isAuthenticated } = useAuth();
  const { propertyId } = useParams<{ propertyId: string }>();
  if (!isAuthenticated || !user || !token || !mayOpen(user)) {
    return <Navigate to="/profile" replace />;
  }
  if (!propertyId) return <Navigate to="/stats" replace />;
  return <ConditionScreen key={`${user.id}:${propertyId}`} token={token} propertyId={propertyId} />;
};

const PROFESSIONAL_FALLBACK =
  'Professional verification is not available: no record here is professionally verified.';

const INSAR_STATE: Record<string, string> = {
  no_linked_measurement: 'No InSAR measurement is linked to this building.',
  synthetic_only: 'Only synthetic (test) InSAR data exists for this building. It is not evidence and is not shown.',
  measured: 'An InSAR measurement is linked to this building.',
};

const RemoteSensingNotice: React.FC<{ insar: InsarNotice | undefined }> = ({ insar }) => {
  if (!insar) return null;
  return (
    <section className="cond-section" aria-labelledby="cond-insar-title" data-testid="insar-notice" data-state={insar.state}>
      <h2 id="cond-insar-title">Remote sensing (InSAR)</h2>
      <p data-testid="insar-state">{INSAR_STATE[insar.state] ?? 'The state of InSAR measurements for this building is not known.'}</p>
      {insar.detail && <p className="cond-hint" data-testid="insar-detail">{insar.detail}</p>}
      {insar.rule && <p className="cond-hint" data-testid="insar-rule">{insar.rule}</p>}
    </section>
  );
};

const Refusal: React.FC<{ error: ConditionApiError; onRetry: () => void; retrying: boolean }> = ({ error, onRetry, retrying }) => {
  if (error.status === 403 || error.status === 404) {
    return (
      <div className="cond-alert cond-alert--error" role="alert" data-testid="condition-refusal" data-status={error.status}>
        <p><strong>{error.status === 403 ? 'You cannot open the building condition records of this listing.' : 'Listing not found.'}</strong></p>
        <p>{error.message}</p>
      </div>
    );
  }
  const unavailable = error.status === 503 || error.status === 0;
  return (
    <div className="cond-alert cond-alert--error" role="alert" data-testid={unavailable ? 'condition-unavailable' : 'condition-error'}
         data-status={error.status} data-code={error.code ?? undefined}>
      <p>
        <strong>
          {error.code === 'twin-not-configured'
            ? 'Building condition records are not set up on this deployment yet.'
            : unavailable
              ? 'Building condition records cannot be reached right now.'
              : 'The building condition records could not be loaded.'}
        </strong>
      </p>
      <p>{error.message}</p>
      <p>Nothing is shown rather than something out of date.</p>
      <button type="button" className="btn btn-secondary cond-btn" data-testid="condition-retry" onClick={onRetry} disabled={retrying}>
        {retrying ? 'Trying again…' : 'Try again'}
      </button>
    </div>
  );
};

const Linked: React.FC<{ data: ConditionLinked; token: string; propertyId: string }> = ({ data, token, propertyId }) => {
  const refresh = useRefreshCondition(propertyId);
  return (
    <>
      {data.note && <p className="cond-notice" data-testid="condition-note">{data.note}</p>}
      <CurrentCondition attributes={data.attributes ?? []} />

      {(data.precedence?.length || data.recency_rule) && (
        <details className="cond-profile" data-testid="condition-precedence">
          <summary>How the current value is chosen when sources disagree</summary>
          {data.precedence && (
            <ol>
              {data.precedence.map((p) => <li key={p.tier} value={p.tier}><strong>{p.name}</strong> — {p.rule}</li>)}
            </ol>
          )}
          {data.recency_rule && <p>{data.recency_rule}</p>}
        </details>
      )}

      <RemoteSensingNotice insar={data.remote_sensing?.insar} />

      <ConditionSubmitForm
        token={token}
        propertyId={propertyId}
        attributes={data.attributes ?? []}
        onSubmitted={() => { void refresh(); }}
      />

      <SubmissionsList submissions={data.submissions ?? []} />
      <BimSection token={token} propertyId={propertyId} />
    </>
  );
};

const ConditionScreen: React.FC<{ token: string; propertyId: string }> = ({ token, propertyId }) => {
  const location = useLocation();
  const condition = usePropertyCondition(token, propertyId);
  const title = (location.state as { title?: unknown } | null)?.title;
  const data = condition.data;
  const linked = data && data.linked ? data : null;
  const professional = linked?.professional_verification;

  return (
    <div className="cond-page">
      <PageMeta title="Building condition & BIM" description="The owner's building condition statements and BIM model for a listing." />
      <div className="cond-container">
        <Link to="/stats" className="cond-back" data-testid="condition-back">
          <Icon name="chevronLeft" size={14} />
          Back to dashboard
        </Link>

        <header className="cond-header">
          <h1>Building condition &amp; BIM</h1>
          <p className="cond-header__context" data-testid="condition-property">
            {typeof title === 'string' && title ? <><strong>{title}</strong> · </> : null}
            Listing {propertyId}
            {linked?.wsp_id ? <> · Building {linked.wsp_id}</> : null}
          </p>

          {linked?.development_data && (
            <div className="cond-dev" data-testid="development-data">
              <span className="cond-dev__badge" data-testid="development-data-badge">
                {linked.development_label || 'Development data'}
              </span>
              {linked.development_note && <p data-testid="development-data-note">{linked.development_note}</p>}
            </div>
          )}

          <p className="cond-disclaimer" role="note" data-testid="condition-disclaimer">
            {linked?.disclaimer || FALLBACK_DISCLAIMER}
          </p>
          {professional?.available !== true && (
            <p className="cond-notice" data-testid="professional-verification-notice">
              {professional?.reason || PROFESSIONAL_FALLBACK}
            </p>
          )}
        </header>

        {condition.isLoading && (
          <p role="status" data-testid="condition-loading">
            <RadarLoader size="sm" decorative inline />Loading the building condition records…
          </p>
        )}

        {condition.isError && (
          <Refusal error={condition.error} onRetry={() => { void condition.refetch(); }} retrying={condition.isFetching} />
        )}

        {!condition.isError && data && !data.linked && (
          <div className="cond-alert cond-alert--info" data-testid="condition-not-linked" data-link-status={data.link_status}>
            <p><strong>This listing is not linked to a building yet.</strong></p>
            <p>{data.not_linked.message}</p>
            {data.configured === false && (
              <p data-testid="condition-not-configured">Building condition records are not set up on this deployment yet.</p>
            )}
          </div>
        )}

        {!condition.isError && linked && <Linked data={linked} token={token} propertyId={propertyId} />}
      </div>
    </div>
  );
};

export default PropertyConditionPage;
