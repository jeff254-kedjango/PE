// Current condition of the building, one row per vocabulary attribute, with what makes each value
// trustworthy or not said next to it: source category, evidence state, confidence (unknown stays
// "unknown"), provenance (or PROVENANCE MISSING), "Not verified" unless the server says verified,
// every conflicting live value, and the full history including superseded statements.
import React from 'react';
import type { Assertion, AttributeView } from '../../api/propertyCondition';
import {
  NOT_RECORDED, PROVENANCE_MISSING, basisLabel, confidenceText, formatValue, formatWhen, submittedBy,
} from './conditionText';

const ProvenanceLine: React.FC<{ assertion: Assertion }> = ({ assertion }) => {
  const p = assertion.provenance;
  if (!p || !p.present) {
    return (
      <p className="cond-prov cond-prov--missing" data-testid="provenance-missing" role="note">
        {PROVENANCE_MISSING}
      </p>
    );
  }
  const parts = [
    p.source_name || p.source_id ? `Source: ${[p.source_name, p.source_id && `(${p.source_id})`].filter(Boolean).join(' ')}` : null,
    p.source_version ? `version ${p.source_version}` : null,
    p.method ? `method: ${p.method}` : null,
  ].filter(Boolean);
  return (
    <p className="cond-prov" data-testid="provenance-line">
      {parts.length ? parts.join(' · ') : 'Source recorded without a name'}
    </p>
  );
};

/** Everything said about one assertion besides its value. `verified` is only ever true when the server
 *  says so AND the provenance is present — anything else reads "Not verified". */
export const AssertionFacts: React.FC<{ assertion: Assertion; idPrefix: string }> = ({ assertion, idPrefix }) => {
  const verified = assertion.verified === true && assertion.provenance?.present === true;
  return (
    <div className="cond-facts">
      <ul className="cond-facts__list">
        <li data-testid={`${idPrefix}-source`}>{assertion.source_category_label || 'Source unknown'}</li>
        <li data-testid={`${idPrefix}-evidence`}>{assertion.evidence_state_label || assertion.evidence_state}</li>
        <li data-testid={`${idPrefix}-confidence`}>Confidence: {confidenceText(assertion)}</li>
        <li data-testid={`${idPrefix}-verified`} className={verified ? 'cond-verified' : 'cond-unverified'}>
          {verified ? 'Verified' : 'Not verified'}
        </li>
        <li>Recorded {formatWhen(assertion.recorded_at)}</li>
      </ul>
      <ProvenanceLine assertion={assertion} />
    </div>
  );
};

const Limitations: React.FC<{ items: string[] | undefined }> = ({ items }) =>
  items && items.length > 0 ? (
    <ul className="cond-limitations" aria-label="Limitations">
      {items.map((text, i) => <li key={i}>{text}</li>)}
    </ul>
  ) : null;

const HistoryEntry: React.FC<{ assertion: Assertion; attribute: string; index: number }> = ({ assertion, attribute, index }) => {
  const superseded = !!assertion.superseded_at || assertion.live === false;
  return (
    <li className={`cond-history__item${superseded ? ' cond-history__item--superseded' : ''}`}
        data-testid={`history-entry-${attribute}-${index}`} data-superseded={superseded ? 'true' : 'false'}>
      <p className="cond-history__value">
        <strong>{formatValue(assertion.value, assertion.unit)}</strong>
        {superseded
          ? <span className="cond-tag cond-tag--muted" data-testid={`history-superseded-${attribute}-${index}`}>
              Superseded{assertion.superseded_at ? ` ${formatWhen(assertion.superseded_at)}` : ''}
            </span>
          : <span className="cond-tag">Live</span>}
      </p>
      <p className="cond-history__who">
        Submitted by: {submittedBy(assertion)}
        {assertion.submission && (
          <> · {basisLabel(assertion.submission.basis)} · {assertion.submission.evidence_items}{' '}
            evidence {assertion.submission.evidence_items === 1 ? 'item' : 'items'}</>
        )}
        {assertion.valid_from && <> · valid from {formatWhen(assertion.valid_from)}</>}
        {assertion.valid_to && <> · valid to {formatWhen(assertion.valid_to)}</>}
      </p>
      <AssertionFacts assertion={assertion} idPrefix={`history-${attribute}-${index}`} />
      <Limitations items={assertion.limitations} />
    </li>
  );
};

const AttributeRow: React.FC<{ attribute: AttributeView }> = ({ attribute: a }) => {
  const current = a.current;
  const history = a.history ?? [];
  return (
    <li className="cond-row" data-testid={`condition-row-${a.attribute}`} data-state={a.state}>
      <div className="cond-row__head">
        <h3 className="cond-row__label">{a.label}</h3>
        {a.has_conflict && (
          <span className="cond-tag cond-tag--conflict" data-testid={`conflict-badge-${a.attribute}`}>Conflict</span>
        )}
      </div>
      {a.note && <p className="cond-row__note">{a.note}</p>}

      {current ? (
        <>
          <p className="cond-row__value" data-testid={`condition-value-${a.attribute}`}>
            {formatValue(current.value, current.unit ?? a.unit)}
          </p>
          <AssertionFacts assertion={current} idPrefix={`condition-${a.attribute}`} />
          <Limitations items={current.limitations} />
        </>
      ) : (
        <p className="cond-row__value cond-row__value--none" data-testid={`condition-value-${a.attribute}`}>
          {NOT_RECORDED}
        </p>
      )}

      {a.has_conflict && (
        <details className="cond-conflicts" open data-testid={`conflicts-${a.attribute}`}>
          <summary>
            {a.conflicts.length} other live {a.conflicts.length === 1 ? 'value conflicts' : 'values conflict'} with the current one
          </summary>
          <ul className="cond-conflicts__list">
            {a.conflicts.map((c, i) => (
              <li key={c.assertion_uid ?? i} data-testid={`conflict-value-${a.attribute}-${i}`}>
                <p><strong>{formatValue(c.value, c.unit ?? a.unit)}</strong></p>
                <AssertionFacts assertion={c} idPrefix={`conflict-${a.attribute}-${i}`} />
              </li>
            ))}
          </ul>
        </details>
      )}

      {history.length > 0 && (
        <details className="cond-history" data-testid={`condition-history-${a.attribute}`}>
          <summary data-testid={`condition-history-toggle-${a.attribute}`}>
            History ({history.length} {history.length === 1 ? 'statement' : 'statements'}, superseded ones included)
          </summary>
          <ol className="cond-history__list">
            {history.map((h, i) => (
              <HistoryEntry key={h.assertion_uid ?? i} assertion={h} attribute={a.attribute} index={i} />
            ))}
          </ol>
        </details>
      )}
    </li>
  );
};

const CurrentCondition: React.FC<{ attributes: AttributeView[] }> = ({ attributes }) => (
  <section className="cond-section" aria-labelledby="cond-current-title" data-testid="condition-current">
    <h2 id="cond-current-title">Current condition</h2>
    {attributes.length === 0 ? (
      <p className="cond-empty">No condition attributes are defined for this building.</p>
    ) : (
      <ul className="cond-rows">
        {attributes.map((a) => <AttributeRow key={a.attribute} attribute={a} />)}
      </ul>
    )}
  </section>
);

export default CurrentCondition;
