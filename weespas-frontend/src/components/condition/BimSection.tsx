// BIM model (IFC) of the building: the supported profile, the upload, its outcome (accepted / rejected /
// quarantined — each with the server's reasons), every IFC submission, the current product and its
// withdrawal. The product is visible to the owner only: there is no public BIM product and no download.
import React, { useRef, useState } from 'react';
import {
  ConditionApiError, uploadBim, withdrawBim,
  type BimLinked, type BimProduct, type BimUploadOutcome,
} from '../../api/propertyCondition';
import { useBimProfile, usePropertyBim } from '../../hooks/usePropertyCondition';
import RadarLoader from '../ui/RadarLoader';
import { formatBytes, formatWhen, humanise, shortSha } from './conditionText';

// ── generic, defensive rendering of server-described structures (the profile, a product's facts) ─────

const isRecord = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);

const Generic: React.FC<{ value: unknown }> = ({ value }) => {
  if (value === null || value === undefined || value === '') return <span>—</span>;
  if (Array.isArray(value)) {
    if (value.length === 0) return <span>—</span>;
    if (value.every((v) => !isRecord(v) && !Array.isArray(v))) return <span>{value.map(String).join(', ')}</span>;
    return <ul className="cond-kv__list">{value.map((v, i) => <li key={i}><Generic value={v} /></li>)}</ul>;
  }
  if (isRecord(value)) {
    return (
      <dl className="cond-kv">
        {Object.entries(value).map(([k, v]) => (
          <div key={k} className="cond-kv__row">
            <dt>{humanise(k)}</dt>
            <dd><Generic value={v} /></dd>
          </div>
        ))}
      </dl>
    );
  }
  return <span>{String(value)}</span>;
};

const STATUS_TEXT: Record<string, string> = {
  accepted: 'Accepted',
  rejected: 'Rejected',
  quarantined: 'Quarantined',
  withdrawn: 'Withdrawn',
};
const statusText = (status: string) => STATUS_TEXT[status] ?? humanise(status);

const StatusBadge: React.FC<{ status: string; testId?: string }> = ({ status, testId }) => (
  <span className={`cond-tag cond-tag--bim-${STATUS_TEXT[status] ? status : 'other'}`} data-testid={testId} data-status={status}>
    {statusText(status)}
  </span>
);

const OUTCOME_LEAD: Record<string, string> = {
  rejected: 'The file is outside the supported IFC profile. It was not processed and was not kept. What to change:',
  quarantined: 'The file is not what it claims to be (or exceeds a limit). It was isolated and will never be processed or shown. Reason:',
};

const storeyCount = (storeys: unknown): string | null =>
  typeof storeys === 'number' ? String(storeys) : Array.isArray(storeys) ? String(storeys.length) : null;

// ── pieces ───────────────────────────────────────────────────────────────────────────────────────────

const ProfileSummary: React.FC<{ token: string; propertyId: string }> = ({ token, propertyId }) => {
  const profile = useBimProfile(token, propertyId, true);
  return (
    <details className="cond-profile" data-testid="bim-profile">
      <summary>Which IFC files are supported</summary>
      {profile.isLoading && <p role="status">Loading the supported profile…</p>}
      {profile.isError && (
        <p className="cond-alert cond-alert--error" role="alert" data-testid="bim-profile-error">
          The supported profile could not be loaded: {profile.error.message}
        </p>
      )}
      {profile.data && (
        <div data-testid="bim-profile-body">
          {profile.data.note && <p>{profile.data.note}</p>}
          <Generic value={profile.data.profile} />
        </div>
      )}
    </details>
  );
};

const Outcome: React.FC<{ outcome: BimUploadOutcome }> = ({ outcome }) => {
  const { body, status } = outcome;
  const accepted = body.status === 'accepted';
  return (
    <div className={`cond-alert ${accepted ? 'cond-alert--ok' : 'cond-alert--error'}`} role={accepted ? 'status' : 'alert'}
         data-testid="bim-outcome" data-status={body.status} data-http={status} data-replay={body.replay ? 'true' : 'false'}>
      <p>
        <StatusBadge status={body.status} />{' '}
        {accepted
          ? (body.replay || status === 200
            ? 'This exact file is already the current model. Nothing was changed.'
            : 'The file was validated and converted. It is now the current model — visible to you only.')
          : (OUTCOME_LEAD[body.status] ?? 'The file was not accepted.')}
      </p>
      {body.reasons.length > 0 && (
        <ul className="cond-reasons">
          {body.reasons.map((r, i) => (
            <li key={`${r.code}-${i}`} data-testid="bim-reason" data-code={r.code}>{r.message}</li>
          ))}
        </ul>
      )}
      {!accepted && (
        <p className="cond-field__help" data-testid="bim-outcome-published">
          Not published.{body.original_retained === false ? ' The original file was not kept.' : ''}
          {body.original_retained === true ? ' The original file is held in isolation.' : ''}
        </p>
      )}
      {accepted && body.limitations && body.limitations.length > 0 && (
        <ul className="cond-limitations" aria-label="Limitations">
          {body.limitations.map((l, i) => <li key={i}>{l}</li>)}
        </ul>
      )}
      {body.development_data && <p>{body.development_label ?? 'Development data'}: this is not a model of a real building.</p>}
      {body.disclaimer && <p>{body.disclaimer}</p>}
    </div>
  );
};

const KNOWN_FACTS = ['schema', 'storeys', 'element_counts', 'exterior_elements', 'interior_elements', 'triangle_count'];

const CurrentProduct: React.FC<{ product: BimProduct; onWithdraw: (reason: string) => Promise<void> }> = ({ product, onWithdraw }) => {
  const [confirming, setConfirming] = useState(false);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const facts = product.facts ?? {};
  const storeys = storeyCount(facts.storeys);
  const counts = isRecord(facts.element_counts) ? Object.entries(facts.element_counts) : [];
  const otherFacts = Object.fromEntries(Object.entries(facts).filter(([k]) => !KNOWN_FACTS.includes(k)));
  const prov = product.provenance;
  const run = prov?.processing_run;

  const withdraw = async () => {
    setBusy(true);
    setError(null);
    try {
      await onWithdraw(reason);
      setConfirming(false);
      setReason('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'The model could not be withdrawn.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="cond-product" data-testid="bim-current-product" data-product={product.product_uid}>
      <h3>Current model</h3>
      <p className="cond-product__private" data-testid="bim-private-note">Visible to you only — there is no public BIM product.</p>
      {product.development_data && <p><span className="cond-tag cond-tag--dev">Development data</span></p>}
      <dl className="cond-kv">
        <div className="cond-kv__row"><dt>IFC schema</dt><dd data-testid="bim-fact-schema">{typeof facts.schema === 'string' ? facts.schema : 'not stated'}</dd></div>
        <div className="cond-kv__row"><dt>Storeys</dt><dd data-testid="bim-fact-storeys">{storeys ?? 'not stated'}</dd></div>
        <div className="cond-kv__row"><dt>Exterior elements</dt><dd data-testid="bim-fact-exterior">{facts.exterior_elements ?? 'not stated'}</dd></div>
        <div className="cond-kv__row"><dt>Interior elements</dt><dd data-testid="bim-fact-interior">{facts.interior_elements ?? 'not stated'}</dd></div>
        <div className="cond-kv__row">
          <dt>Elements by type</dt>
          <dd data-testid="bim-fact-element-counts">{counts.length ? counts.map(([k, n]) => `${k}: ${String(n)}`).join(', ') : 'not stated'}</dd>
        </div>
        {facts.triangle_count !== undefined && (
          <div className="cond-kv__row"><dt>Triangles</dt><dd>{String(facts.triangle_count)}</dd></div>
        )}
        <div className="cond-kv__row">
          <dt>Converter</dt>
          <dd data-testid="bim-converter">{product.converter ?? 'not stated'}{product.converter_version ? ` ${product.converter_version}` : ''}</dd>
        </div>
        {product.profile && <div className="cond-kv__row"><dt>Profile</dt><dd>{product.profile}</dd></div>}
        <div className="cond-kv__row">
          <dt>Original file</dt>
          <dd data-testid="bim-original">
            sha256 <code>{shortSha(product.ifc_sha256)}</code> · {formatBytes(product.ifc_bytes)}
            {product.original_retained === false ? ' · original not retained' : ''}
          </dd>
        </div>
        <div className="cond-kv__row"><dt>Recorded</dt><dd>{formatWhen(product.recorded_at)}</dd></div>
      </dl>

      <h4>Provenance</h4>
      {prov && prov.state !== 'PROVENANCE MISSING' ? (
        <p className="cond-prov" data-testid="bim-provenance">
          {[
            prov.source_name || prov.source_id ? `Source: ${[prov.source_name, prov.source_id && `(${prov.source_id})`].filter(Boolean).join(' ')}` : null,
            prov.method ? `method: ${prov.method}` : null,
            run?.tool ? `processed by ${run.tool}${run.tool_version ? ` ${run.tool_version}` : ''}${run.config_id ? ` (config ${run.config_id})` : ''}` : null,
          ].filter(Boolean).join(' · ') || 'Source recorded without a name'}
        </p>
      ) : (
        <p className="cond-prov cond-prov--missing" data-testid="bim-provenance-missing">PROVENANCE MISSING</p>
      )}
      {run?.inputs && run.inputs.length > 0 && (
        <ul className="cond-files" aria-label="Processing inputs">
          {run.inputs.map((input, i) => (
            <li key={`${input.sha256}-${i}`}>{humanise(input.role)} · sha256 <code>{shortSha(input.sha256)}</code> · {formatBytes(input.bytes)}</li>
          ))}
        </ul>
      )}
      {prov?.limitations && prov.limitations.length > 0 && (
        <ul className="cond-limitations" aria-label="Limitations" data-testid="bim-limitations">
          {prov.limitations.map((l, i) => <li key={i}>{l}</li>)}
        </ul>
      )}
      {Object.keys(otherFacts).length > 0 && (
        <details className="cond-profile">
          <summary>Other facts read from the file</summary>
          <Generic value={otherFacts} />
        </details>
      )}

      {!confirming ? (
        <button type="button" className="btn btn-secondary cond-btn cond-btn--danger" data-testid="bim-withdraw"
                onClick={() => { setConfirming(true); setError(null); }}>
          Withdraw model
        </button>
      ) : (
        <div className="cond-withdraw" role="group" aria-labelledby="cond-withdraw-title" data-testid="bim-withdraw-confirm">
          <p id="cond-withdraw-title"><strong>Withdraw this model?</strong> It stops being the current model. The record of the submission is kept.</p>
          <div className="cond-field">
            <label htmlFor="cond-withdraw-reason">Reason (optional)</label>
            <input id="cond-withdraw-reason" data-testid="bim-withdraw-reason" type="text" maxLength={300} value={reason}
                   onChange={(e) => setReason(e.target.value)} />
          </div>
          {error && <p className="cond-alert cond-alert--error" role="alert" data-testid="bim-withdraw-error">{error}</p>}
          <div className="cond-actions">
            <button type="button" className="btn btn-ghost cond-btn" data-testid="bim-withdraw-cancel" disabled={busy}
                    onClick={() => setConfirming(false)}>
              Keep the model
            </button>
            <button type="button" className="btn btn-primary cond-btn cond-btn--danger" data-testid="bim-withdraw-confirm-button"
                    disabled={busy} onClick={withdraw}>
              {busy ? 'Withdrawing…' : 'Yes, withdraw'}
            </button>
          </div>
        </div>
      )}
    </div>
  );
};

const ProductList: React.FC<{ products: BimProduct[] }> = ({ products }) => (
  <div data-testid="bim-products">
    <h3>All IFC submissions</h3>
    {products.length === 0 ? (
      <p className="cond-empty" data-testid="bim-products-empty">No IFC file has been submitted for this building.</p>
    ) : (
      <ul className="cond-submissions">
        {products.map((p) => (
          <li key={p.product_uid} className="cond-submission" data-testid={`bim-product-${p.product_uid}`}>
            <p className="cond-submission__head">
              <StatusBadge status={p.status} testId={`bim-product-status-${p.product_uid}`} />
              {p.current && <span className="cond-tag">Current</span>}
              {' '}{formatWhen(p.recorded_at)} · {p.submitted_by_caller === false ? 'Another authorised party' : 'You'}
              {' · '}sha256 <code>{shortSha(p.ifc_sha256)}</code> · {formatBytes(p.ifc_bytes)}
            </p>
            {p.reasons && p.reasons.length > 0 && (
              <ul className="cond-reasons">
                {p.reasons.map((r, i) => <li key={`${r.code}-${i}`} data-code={r.code}>{r.message}</li>)}
              </ul>
            )}
          </li>
        ))}
      </ul>
    )}
  </div>
);

// ── the section ──────────────────────────────────────────────────────────────────────────────────────

const BimSection: React.FC<{ token: string; propertyId: string }> = ({ token, propertyId }) => {
  const bim = usePropertyBim(token, propertyId);
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<BimUploadOutcome | null>(null);
  const [problem, setProblem] = useState<{ text: string; code: string | null; server: boolean } | null>(null);
  const [withdrawn, setWithdrawn] = useState<string | null>(null);

  const data = bim.data;
  const linked: BimLinked | null = data && data.linked ? data : null;
  const maxBytes = data?.max_bytes;

  const upload = async (event: React.FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setOutcome(null);
    setWithdrawn(null);
    if (!file) {
      setProblem({ text: 'Choose an IFC file (.ifc) to upload.', code: null, server: false });
      return;
    }
    if (!file.name.toLowerCase().endsWith('.ifc')) {
      setProblem({ text: 'Upload an IFC file (.ifc, ISO 10303-21 text). ifcZIP and ifcXML are not supported.', code: null, server: false });
      return;
    }
    if (typeof maxBytes === 'number' && file.size > maxBytes) {
      setProblem({ text: `The IFC file is larger than ${formatBytes(maxBytes)}.`, code: null, server: false });
      return;
    }
    setProblem(null);
    setBusy(true);
    try {
      setOutcome(await uploadBim(token, propertyId, file));
      setFile(null);
      if (input.current) input.current.value = '';
      await bim.refetch();
    } catch (err) {
      const e = err instanceof ConditionApiError ? err : null;
      setProblem({ text: e?.message ?? (err instanceof Error ? err.message : 'The file could not be uploaded.'), code: e?.code ?? null, server: true });
    } finally {
      setBusy(false);
    }
  };

  const withdraw = (productUid: string) => async (reason: string) => {
    const out = await withdrawBim(token, propertyId, productUid, reason);
    setOutcome(null);
    setWithdrawn(out.note || 'The model was withdrawn.');
    await bim.refetch();
  };

  return (
    <section className="cond-section" aria-labelledby="cond-bim-title" data-testid="bim-section">
      <h2 id="cond-bim-title">BIM model (IFC)</h2>

      {bim.isLoading && <p role="status" data-testid="bim-loading"><RadarLoader size="sm" decorative inline />Loading the BIM submissions…</p>}

      {bim.isError && (
        <div className="cond-alert cond-alert--error" role="alert" data-testid="bim-error" data-status={bim.error.status}
             data-code={bim.error.code ?? undefined}>
          <p>{bim.error.message}</p>
          <button type="button" className="btn btn-secondary cond-btn" data-testid="bim-retry" onClick={() => bim.refetch()}>Try again</button>
        </div>
      )}

      {data && !data.linked && (
        <p className="cond-alert cond-alert--info" data-testid="bim-not-linked">{data.not_linked.message}</p>
      )}

      {linked && (
        <>
          {linked.configured === false && (
            <p className="cond-alert cond-alert--info" data-testid="bim-not-configured">
              BIM models are not available on this deployment yet.
            </p>
          )}
          {linked.note && <p className="cond-hint">{linked.note}</p>}
          {linked.access && <p className="cond-hint" data-testid="bim-access">{linked.access}</p>}

          <ProfileSummary token={token} propertyId={propertyId} />

          <form className="cond-form" onSubmit={upload} noValidate data-testid="bim-upload-form" aria-busy={busy}>
            <div className="cond-field">
              <label htmlFor="cond-bim-file">IFC file (.ifc)</label>
              <input id="cond-bim-file" ref={input} data-testid="bim-upload-input" type="file" accept=".ifc"
                     aria-describedby="cond-bim-file-help" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
              <p className="cond-field__help" id="cond-bim-file-help" data-testid="bim-max-size">
                {typeof maxBytes === 'number' ? `Maximum size: ${formatBytes(maxBytes)}. ` : ''}
                The file is validated before anything is processed. The model is shown to you only.
              </p>
            </div>
            {problem && (
              <p className="cond-alert cond-alert--error" role="alert" data-testid="bim-upload-error"
                 data-source={problem.server ? 'server' : 'form'} data-code={problem.code ?? undefined}>
                {problem.text}
              </p>
            )}
            <button type="submit" className="btn btn-primary cond-btn" data-testid="bim-upload-submit" disabled={busy}>
              {busy ? 'Uploading and validating…' : 'Upload IFC file'}
            </button>
          </form>

          {outcome && <Outcome outcome={outcome} />}
          {withdrawn && <p className="cond-alert cond-alert--ok" role="status" data-testid="bim-withdrawn">{withdrawn}</p>}

          {linked.current ? (
            <CurrentProduct key={linked.current.product_uid} product={linked.current} onWithdraw={withdraw(linked.current.product_uid)} />
          ) : (
            <p className="cond-empty" data-testid="bim-no-current">
              There is no current BIM model for this building. That is not a statement about the building.
            </p>
          )}

          <ProductList products={linked.products ?? []} />
        </>
      )}
    </section>
  );
};

export default BimSection;
