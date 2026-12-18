// The submissions made for this building, with their evidence items as facts (type, size, checksum).
// There is deliberately no download link: evidence stays in the private store of the listing.
import React from 'react';
import type { ConditionSubmission } from '../../api/propertyCondition';
import { basisLabel, formatBytes, formatWhen, mediaLabel, shortSha } from './conditionText';

const SubmissionsList: React.FC<{ submissions: ConditionSubmission[] }> = ({ submissions }) => (
  <section className="cond-section" aria-labelledby="cond-submissions-title" data-testid="condition-submissions">
    <h2 id="cond-submissions-title">Submissions</h2>
    {submissions.length === 0 ? (
      <p className="cond-empty" data-testid="condition-submissions-empty">Nothing has been submitted for this building yet.</p>
    ) : (
      <ul className="cond-submissions">
        {submissions.map((s) => (
          <li key={s.submission_uid} className="cond-submission" data-testid={`submission-${s.submission_uid}`}>
            <p className="cond-submission__head">
              <strong>{s.submitted_by_caller ? 'You' : 'Another authorised party'}</strong>
              {' · '}{formatWhen(s.submitted_at)}{' · '}{basisLabel(s.basis)}
              {s.development_data && <span className="cond-tag cond-tag--dev">Development data</span>}
            </p>
            {s.statement && <p className="cond-submission__statement">“{s.statement}”</p>}
            {s.evidence.length === 0 ? (
              <p className="cond-field__help">No evidence file.</p>
            ) : (
              <ul className="cond-files" aria-label="Evidence items">
                {s.evidence.map((e, i) => (
                  <li key={`${e.sha256}-${i}`} data-testid={`evidence-${s.submission_uid}-${i}`}>
                    {mediaLabel(e.media_type)} · {formatBytes(e.bytes)} · sha256 <code>{shortSha(e.sha256)}</code>
                  </li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ul>
    )}
    <p className="cond-field__help">Evidence files are kept in the private store of this listing. They cannot be downloaded from here.</p>
  </section>
);

export default SubmissionsList;
