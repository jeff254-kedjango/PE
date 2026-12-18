// "Submit a condition statement": the owner states one or more values about the building, with the basis
// of the statement and — unless it is their own knowledge — evidence files. The form is built from the
// server's vocabulary (attributes the owner may submit, value kind, allowed values, unit). Its checks only
// mirror the rules so an obvious mistake is caught early; the server is the authority and its message is
// shown as given. A submission is recorded as "Submitted — not verified": never as verified.
import React, { useMemo, useRef, useState } from 'react';
import {
  BASES, ConditionApiError, submitAssertions,
  type AssertionInput, type AttributeView, type Basis, type SubmissionPayload, type SubmissionResult,
} from '../../api/propertyCondition';
import {
  BASIS_LABELS, EVIDENCE_ACCEPT, EVIDENCE_TYPES, MAX_EVIDENCE_FILES, MAX_STATEMENT, displayUnit, formatBytes,
  humanise, mediaLabel, ownLiveAssertion,
} from './conditionText';

interface Draft {
  key: number;
  attribute: string;
  value: string;
  confidence: string;
  validFrom: string;
  supersede: boolean;
}

const emptyDraft = (key: number): Draft => ({ key, attribute: '', value: '', confidence: '', validFrom: '', supersede: false });

/** `condition-form-value` for the first statement, `condition-form-value-1` for the second, … */
const tid = (name: string, index: number) => (index === 0 ? `condition-form-${name}` : `condition-form-${name}-${index}`);

const SUBMITTED_LABEL = 'Submitted — not verified';

/** The assertion to send for a draft, or the reason it cannot be sent. */
function draftToAssertion(draft: Draft, attribute: AttributeView | undefined): AssertionInput | string {
  if (!attribute) return 'Choose what the statement is about.';
  const raw = draft.value.trim();
  if (!raw) return `Enter a value for “${attribute.label}”.`;
  let value: string | number = raw;
  if (attribute.value_kind === 'integer') {
    if (!/^-?\d+$/.test(raw)) return `“${attribute.label}” must be a whole number.`;
    value = Number(raw);
  } else if (attribute.value_kind === 'number') {
    value = Number(raw);
    if (!Number.isFinite(value)) return `“${attribute.label}” must be a number.`;
  } else if (attribute.value_kind === 'category') {
    if (attribute.allowed_values && !attribute.allowed_values.includes(raw)) return `Choose one of the listed values for “${attribute.label}”.`;
  } else if (attribute.value_kind === 'date') {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) return `“${attribute.label}” must be a date.`;
  }
  const out: AssertionInput = { attribute: attribute.attribute, value, unit: attribute.unit };
  const conf = draft.confidence.trim();
  if (conf) {
    const n = Number(conf);
    if (!Number.isFinite(n) || n < 0 || n > 1) return 'Confidence must be between 0 and 1, or left empty (unknown).';
    out.confidence = n;
  }
  if (draft.validFrom) out.valid_from = draft.validFrom;
  if (draft.supersede) {
    const own = ownLiveAssertion(attribute);
    if (own) out.supersedes = own.assertion_uid;
  }
  return out;
}

interface Props {
  token: string;
  propertyId: string;
  attributes: AttributeView[];
  /** Called after the server recorded the submission (the caller refreshes the records). */
  onSubmitted: (result: SubmissionResult) => void;
}

const ConditionSubmitForm: React.FC<Props> = ({ token, propertyId, attributes, onSubmitted }) => {
  const submittable = useMemo(() => attributes.filter((a) => a.owner_submittable), [attributes]);
  const byKey = useMemo(() => new Map(submittable.map((a) => [a.attribute, a])), [submittable]);
  const nextKey = useRef(1);
  const fileInput = useRef<HTMLInputElement>(null);

  const [drafts, setDrafts] = useState<Draft[]>([emptyDraft(0)]);
  const [basis, setBasis] = useState<Basis>('owner_knowledge');
  const [statement, setStatement] = useState('');
  const [files, setFiles] = useState<File[]>([]);
  const [problem, setProblem] = useState<{ text: string; server: boolean; code?: string | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<SubmissionResult | null>(null);

  const patch = (key: number, change: Partial<Draft>) =>
    setDrafts((list) => list.map((d) => (d.key === key ? { ...d, ...change } : d)));

  const needsFile = basis !== 'owner_knowledge';

  const validate = (): SubmissionPayload | string => {
    const assertions: AssertionInput[] = [];
    for (const draft of drafts) {
      const made = draftToAssertion(draft, byKey.get(draft.attribute));
      if (typeof made === 'string') return made;
      assertions.push(made);
    }
    if (statement.length > MAX_STATEMENT) return `The statement can be at most ${MAX_STATEMENT} characters.`;
    if (files.length > MAX_EVIDENCE_FILES) return `Attach at most ${MAX_EVIDENCE_FILES} evidence files.`;
    const wrong = files.find((f) => !EVIDENCE_TYPES.includes(f.type));
    if (wrong) return `“${wrong.name}” is not a PDF, PNG, JPEG or WebP file.`;
    if (needsFile && files.length === 0) {
      return 'Attach at least one evidence file (PDF, PNG, JPEG or WebP) — or choose “My own knowledge of the building” as the basis.';
    }
    const payload: SubmissionPayload = { basis, assertions };
    if (statement.trim()) payload.statement = statement.trim();
    return payload;
  };

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setResult(null);
    const payload = validate();
    if (typeof payload === 'string') {
      setProblem({ text: payload, server: false });
      return;
    }
    setProblem(null);
    setBusy(true);
    try {
      const out = await submitAssertions(token, propertyId, payload, files);
      setResult(out);
      setDrafts([emptyDraft(nextKey.current++)]);
      setStatement('');
      setFiles([]);
      setBasis('owner_knowledge');
      if (fileInput.current) fileInput.current.value = '';
      onSubmitted(out);
    } catch (err) {
      const e = err instanceof ConditionApiError ? err : null;
      setProblem({
        text: e?.message ?? (err instanceof Error ? err.message : 'The statement could not be submitted.'),
        server: true,
        code: e?.code ?? null,
      });
    } finally {
      setBusy(false);
    }
  };

  if (submittable.length === 0) {
    return (
      <section className="cond-section" aria-labelledby="cond-submit-title" data-testid="condition-form-unavailable">
        <h2 id="cond-submit-title">Submit a condition statement</h2>
        <p className="cond-empty">There is no attribute an owner can submit for this building.</p>
      </section>
    );
  }

  return (
    <section className="cond-section" aria-labelledby="cond-submit-title">
      <h2 id="cond-submit-title">Submit a condition statement</h2>
      <p className="cond-hint">
        What you state here is recorded as “{SUBMITTED_LABEL}”, with your evidence, next to any earlier value.
        It is your statement — not a professional certification.
      </p>

      <form className="cond-form" onSubmit={submit} noValidate data-testid="condition-form" aria-busy={busy}>
        {drafts.map((draft, index) => {
          const attribute = byKey.get(draft.attribute);
          const own = attribute ? ownLiveAssertion(attribute) : null;
          const unit = attribute ? attribute.unit : null;
          const id = (name: string) => `cond-${name}-${draft.key}`;
          return (
            <fieldset key={draft.key} className="cond-form__statement" data-testid={tid('value-group', index)}>
              <legend>Value {index + 1}</legend>

              <div className="cond-field">
                <label htmlFor={id('attribute')}>What is the statement about?</label>
                <select
                  id={id('attribute')}
                  data-testid={tid('attribute', index)}
                  value={draft.attribute}
                  onChange={(e) => patch(draft.key, { attribute: e.target.value, value: '', supersede: false })}
                >
                  <option value="">Choose…</option>
                  {submittable.map((a) => <option key={a.attribute} value={a.attribute}>{a.label}</option>)}
                </select>
                {attribute?.note && <p className="cond-field__help">{attribute.note}</p>}
              </div>

              {attribute && (
                <>
                  <div className="cond-field">
                    <label htmlFor={id('value')}>Value</label>
                    {attribute.value_kind === 'category' ? (
                      <select id={id('value')} data-testid={tid('value', index)} value={draft.value}
                              onChange={(e) => patch(draft.key, { value: e.target.value })}>
                        <option value="">Choose…</option>
                        {(attribute.allowed_values ?? []).map((v) => <option key={v} value={v}>{humanise(v)}</option>)}
                      </select>
                    ) : (
                      <input
                        id={id('value')}
                        data-testid={tid('value', index)}
                        type={attribute.value_kind === 'date' ? 'date' : 'number'}
                        step={attribute.value_kind === 'integer' ? 1 : attribute.value_kind === 'number' ? 'any' : undefined}
                        inputMode={attribute.value_kind === 'integer' ? 'numeric' : attribute.value_kind === 'number' ? 'decimal' : undefined}
                        value={draft.value}
                        onChange={(e) => patch(draft.key, { value: e.target.value })}
                      />
                    )}
                    <p className="cond-field__help" data-testid={tid('unit', index)}>
                      Unit: {displayUnit(unit) || 'none'} (set by the building registry; sent as “{unit ?? ''}”)
                    </p>
                  </div>

                  <div className="cond-field">
                    <label htmlFor={id('confidence')}>Confidence, 0 to 1 (optional)</label>
                    <input id={id('confidence')} data-testid={tid('confidence', index)} type="number" min={0} max={1} step="0.05"
                           inputMode="decimal" value={draft.confidence}
                           onChange={(e) => patch(draft.key, { confidence: e.target.value })}
                           aria-describedby={id('confidence-help')} />
                    <p className="cond-field__help" id={id('confidence-help')}>
                      Leave empty if you are not sure: it is then recorded as “unknown”, never as full confidence.
                    </p>
                  </div>

                  <div className="cond-field">
                    <label htmlFor={id('valid-from')}>True since (optional)</label>
                    <input id={id('valid-from')} data-testid={tid('valid-from', index)} type="date" value={draft.validFrom}
                           onChange={(e) => patch(draft.key, { validFrom: e.target.value })} />
                  </div>

                  {own && (
                    <div className="cond-field cond-field--check">
                      <input id={id('supersedes')} data-testid={tid('supersedes', index)} type="checkbox" checked={draft.supersede}
                             onChange={(e) => patch(draft.key, { supersede: e.target.checked })} />
                      <label htmlFor={id('supersedes')}>
                        This replaces my earlier statement (it stays in the history, marked superseded)
                      </label>
                    </div>
                  )}
                </>
              )}

              {drafts.length > 1 && (
                <button type="button" className="btn btn-ghost cond-btn" data-testid={tid('remove', index)}
                        onClick={() => setDrafts((list) => list.filter((d) => d.key !== draft.key))}>
                  Remove value {index + 1}
                </button>
              )}
            </fieldset>
          );
        })}

        <button type="button" className="btn btn-secondary cond-btn" data-testid="condition-form-add"
                onClick={() => setDrafts((list) => [...list, emptyDraft(nextKey.current++)])}>
          Add another value to this submission
        </button>

        <div className="cond-field">
          <label htmlFor="cond-basis">What is this statement based on?</label>
          <select id="cond-basis" data-testid="condition-form-basis" value={basis}
                  onChange={(e) => setBasis(e.target.value as Basis)}>
            {BASES.map((b) => <option key={b} value={b}>{BASIS_LABELS[b]}</option>)}
          </select>
        </div>

        <div className="cond-field">
          <label htmlFor="cond-statement">Statement (optional)</label>
          <textarea id="cond-statement" data-testid="condition-form-statement" rows={3} maxLength={MAX_STATEMENT}
                    value={statement} onChange={(e) => setStatement(e.target.value)} aria-describedby="cond-statement-help" />
          <p className="cond-field__help" id="cond-statement-help">{statement.length} / {MAX_STATEMENT} characters</p>
        </div>

        <div className="cond-field">
          <label htmlFor="cond-files">
            Evidence files{needsFile ? ' (required for this basis)' : ' (optional)'}
          </label>
          <input id="cond-files" ref={fileInput} data-testid="condition-form-files" type="file" multiple
                 accept={EVIDENCE_ACCEPT} aria-required={needsFile} aria-describedby="cond-files-help"
                 onChange={(e) => setFiles(Array.from(e.target.files ?? []))} />
          <p className="cond-field__help" id="cond-files-help">
            PDF, PNG, JPEG or WebP, up to {MAX_EVIDENCE_FILES} files. Evidence is kept in the private store of this
            listing and is not shown publicly.
          </p>
          {files.length > 0 && (
            <ul className="cond-files" data-testid="condition-form-file-list">
              {files.map((f, i) => <li key={`${f.name}-${i}`}>{f.name} · {mediaLabel(f.type)} · {formatBytes(f.size)}</li>)}
            </ul>
          )}
        </div>

        {problem && (
          <p className="cond-alert cond-alert--error" role="alert" data-testid="condition-form-error"
             data-source={problem.server ? 'server' : 'form'} data-code={problem.code ?? undefined}>
            {problem.text}
          </p>
        )}

        <button type="submit" className="btn btn-primary cond-btn" data-testid="condition-submit" disabled={busy}>
          {busy ? 'Submitting…' : 'Submit statement'}
        </button>
      </form>

      {result && (
        <div className="cond-alert cond-alert--ok" role="status" data-testid="condition-submit-result">
          <p>
            {result.submission.replay ? 'This statement was already recorded' : 'Your statement was recorded'} as “
            <strong data-testid="condition-submit-state">{SUBMITTED_LABEL}</strong>”
            {' '}({result.submission.assertions.length} {result.submission.assertions.length === 1 ? 'value' : 'values'}
            {result.evidence ? `, ${result.evidence.length} evidence ${result.evidence.length === 1 ? 'file' : 'files'}` : ''}).
          </p>
          {result.development_data && <p>{result.development_label ?? 'Development data'}: this is not a record about a real building.</p>}
          {result.disclaimer && <p>{result.disclaimer}</p>}
        </div>
      )}
    </section>
  );
};

export default ConditionSubmitForm;
