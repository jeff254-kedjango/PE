/**
 * Detail panel of a building of the 3D city model (a block of the twin's building tiles) selected in the workspace.
 *
 * Two different things can be selected and the panel never blurs them:
 *   - a building with a PERMANENT identity (wsp_id): its identity record is read through the twin API's lookup by
 *     identity (twinApi.asset — the same call the 2D identity view makes), under the same session and access rules;
 *   - an inventory CANDIDATE: it has no permanent identity. Nothing is looked up for it (the candidate record is
 *     reviewer evidence), it is labelled as a candidate, and its reference is never shown as an identity.
 * What the tile itself states (sources, evidence wording, height) is shown for both, with its uncertainty:
 * a nominal drawing height is "Height unknown", a source-stated height is "unverified", floors appear only when a
 * source asserts them, and the ground is a surface model.
 */
import { useEffect, useState } from "react";
import { TwinApiError, twinApi, type Asset } from "../../lib/twinApi";
import { navigate } from "../../lib/view";
import { describeElevation, describeHeight, evidenceLabel, sourceLabel, type PickedBuilding } from "../../lib/twin3d/identity";
import { Chip, ErrorNote, Section, Spinner, fmt, shortId, statusTone, when } from "../identity/ui";

export function BuildingPanel({ building, identityScope, onClose }: {
  building: PickedBuilding; identityScope: string | undefined; onClose: () => void;
}) {
  const p = building.properties;
  const wspId = building.ref.kind === "wsp" ? building.ref.wspId : null;
  const [asset, setAsset] = useState<Asset | null>(null);
  const [error, setError] = useState<TwinApiError | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    setAsset(null);
    setError(null);
    if (!wspId) return;
    let alive = true;
    twinApi.asset(wspId).then((a) => { if (alive) setAsset(a); }).catch((err) => {
      if (alive) setError(err instanceof TwinApiError ? err : new TwinApiError(0, "error", "The identity service could not be reached"));
    });
    return () => { alive = false; };
  }, [wspId, attempt]);

  const height = describeHeight(p);
  const elevation = describeElevation(p);
  return (
    <div className="text-sm" data-testid="building-panel" data-ref={p.buildingRef} data-kind={building.ref.kind}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-[11px] uppercase tracking-[0.25em] text-slate-400">Selected building</div>
          {wspId ? (
            <>
              <div className="mt-1 break-all font-semibold text-slate-100" data-testid="building-wsp-id">{wspId}</div>
              <div className="mt-1 flex flex-wrap gap-1">
                <Chip tone="cyan" title="A permanent Weespas building identity">Permanent identity</Chip>
                {identityScope === "test" && <Chip tone="amber" title="These identities come from a test registry">Test identity</Chip>}
              </div>
            </>
          ) : (
            <>
              <div className="mt-1 font-semibold text-slate-100" data-testid="building-candidate-id" title={p.candidateId}>{shortId(p.candidateId)}</div>
              <div className="mt-1"><Chip tone="amber" title="An inventory candidate is not a permanent identity">Candidate — no permanent identity</Chip></div>
            </>
          )}
        </div>
        <button type="button" onClick={onClose} aria-label="Close the building panel" data-testid="building-panel-close"
          className="rounded border border-wire-600 px-2 py-0.5 text-xs text-slate-300 hover:border-[#22d3ee]">Close</button>
      </div>

      <Section title="Identity">
        {wspId ? (
          error ? (
            <ErrorNote title={error.status === 404 ? "This identity is not in the registry" : "The identity record could not be loaded"}
              message={error.message} requestId={error.requestId} onRetry={error.status === 404 ? undefined : () => setAttempt((n) => n + 1)} />
          ) : !asset ? (
            <Spinner label="Reading the identity record…" />
          ) : (
            <dl className="grid grid-cols-[8rem,1fr] gap-x-2 gap-y-1 text-xs" data-testid="building-asset" data-wsp={asset.wsp_id}>
              <dt className="text-slate-400">Status</dt>
              <dd data-testid="building-asset-status"><Chip tone={statusTone(asset.status)}>{asset.status}</Chip></dd>
              <dt className="text-slate-400">Kind</dt><dd>{fmt(asset.kind)}</dd>
              <dt className="text-slate-400">Issued</dt><dd>{when(asset.identity?.issued_at ?? asset.created_at)}</dd>
              <dt className="text-slate-400">Geometry version</dt><dd>{fmt(asset.geometry_version)}</dd>
            </dl>
          )
        ) : (
          <p className="text-xs leading-relaxed text-slate-400" data-testid="building-candidate-note">
            This building is a candidate of the building inventory. No permanent Weespas identity has been issued for
            it, so there is no identity record to show. Its candidate reference belongs to one inventory run and is
            not an identifier of the building.
          </p>
        )}
        {wspId && (
          <button type="button" onClick={() => navigate({ view: "identity", wsp: wspId })} data-testid="open-identity-record"
            className="mt-2 rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-[#22d3ee]">
            Open the identity record
          </button>
        )}
      </Section>

      <Section title="Height">
        <div className="flex items-center gap-2" data-testid="building-height" data-unknown={height.unknown ? "true" : "false"}>
          <span className="text-base font-semibold text-slate-100">{height.label}</span>
          {!height.unknown && <Chip tone="amber">Source-reported · unverified</Chip>}
        </div>
        <p className="mt-1 text-xs leading-relaxed text-slate-400">{height.detail}</p>
        <dl className="mt-2 grid grid-cols-[8rem,1fr] gap-x-2 gap-y-1 text-xs">
          <dt className="text-slate-400">Floors</dt>
          <dd data-testid="building-levels">{p.levels === null ? "not stated" : `${p.levels} (stated by OpenStreetMap, unverified)`}</dd>
          <dt className="text-slate-400">Surface elevation</dt>
          <dd data-testid="building-elevation" data-unknown={elevation.unknown ? "true" : "false"} title={elevation.detail}>
            {elevation.unknown ? "Unknown — the surface model has no value here" : `${elevation.label} (surface model, not bare earth)`}
          </dd>
        </dl>
        {elevation.unknown && (
          <p className="mt-1 text-xs leading-relaxed text-slate-400" data-testid="building-elevation-note">{elevation.detail}</p>
        )}
      </Section>

      <Section title="Evidence">
        <dl className="grid grid-cols-[8rem,1fr] gap-x-2 gap-y-1 text-xs">
          <dt className="text-slate-400">State</dt><dd data-testid="building-evidence">{evidenceLabel(p.evidenceStatus)}</dd>
          <dt className="text-slate-400">Sources</dt>
          <dd data-testid="building-sources">{Number.isFinite(p.sources) ? `${p.sources} of 3 footprint sources` : "not available"}</dd>
          <dt className="text-slate-400">Footprint drawn</dt><dd>{sourceLabel(p.canonicalSource)}</dd>
          <dt className="text-slate-400">Footprint record</dt><dd className="break-all" title={p.canonicalFootprintId}>{p.canonicalFootprintId || "not available"}</dd>
          {wspId && <><dt className="text-slate-400">Inventory candidate</dt><dd title={p.candidateId}>{shortId(p.candidateId)}</dd></>}
        </dl>
        <p className="mt-2 text-[11px] leading-relaxed text-slate-400">
          The footprint is the source's own polygon; the other sources' polygons are kept in the inventory. A building
          recorded by one source only is shown like any other.
        </p>
      </Section>
    </div>
  );
}
