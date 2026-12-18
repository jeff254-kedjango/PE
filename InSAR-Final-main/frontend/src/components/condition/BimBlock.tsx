/**
 * The owner's BIM model record (GET /v1/assets/{wsp_id}/bim — owner only, audited) and, on an explicit click, its
 * geometry (the audited tile route: tileset.json, shell.glb, interior.glb), drawn by BimModelPreview. Nothing of the
 * geometry is fetched before the click, and it is fetched once: hiding and showing again reuses what was read.
 */
import { useEffect, useRef, useState } from "react";
import { BIM_CONTENT, parseBimGlb, readBimTileset, wireframe, type BimClass, type BimTileset, type BimWire } from "../../lib/condition/bimGlb";
import { TwinApiError, twinApi, type BimProduct, type BimView } from "../../lib/twinApi";
import { Chip, ErrorNote, Spinner, when } from "../identity/ui";
import { BimModelPreview } from "./BimModelPreview";

const small = "m-0 text-[11px] leading-relaxed text-slate-400";
const button = "rounded border border-wire-600 px-2 py-1 text-xs text-slate-200 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan";
const STATUS_TONE: Record<string, "green" | "red" | "amber" | "neutral"> = { accepted: "green", rejected: "red", quarantined: "amber", withdrawn: "neutral" };

function storeys(v: unknown): string {
  return Array.isArray(v) ? String(v.length) : typeof v === "number" ? String(v) : "not stated";
}
const count = (v: unknown) => (typeof v === "number" ? String(v) : "not stated");

type Model = { state: "idle" } | { state: "loading" } | { state: "ready"; wires: BimWire[]; tileset: BimTileset } | { state: "error"; message: string; requestId: string | null };

/** tileset.json, then every GLB it references (shell always; interior when the product has one). */
export async function loadBimModel(wspId: string, listed: readonly string[] | null): Promise<{ wires: BimWire[]; tileset: BimTileset }> {
  const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(await twinApi.bimTile(wspId, "tileset.json"))));
  const tileset = readBimTileset(doc);
  const wanted = (Object.keys(BIM_CONTENT) as BimClass[]).filter((c) => tileset.files[c] && (c === "shell" || !listed || listed.includes(BIM_CONTENT[c])));
  const wires: BimWire[] = [];
  for (const c of wanted) wires.push(wireframe(parseBimGlb(await twinApi.bimTile(wspId, BIM_CONTENT[c]), c)));
  return { wires, tileset };
}

function ProductFacts({ p }: { p: BimProduct }) {
  const f = p.facts ?? {};
  const prov = p.provenance;
  const present = prov?.present === true && !!prov.source_id;
  const row = (label: string, value: React.ReactNode, testId?: string) => (
    <><dt className="text-slate-400">{label}</dt><dd className="m-0 text-slate-200" data-testid={testId}>{value}</dd></>
  );
  return (
    <>
      <dl className="m-0 mt-2 grid grid-cols-[8.5rem,minmax(0,1fr)] gap-x-2 gap-y-1 text-xs [overflow-wrap:anywhere]" data-testid="bim-facts">
        {row("IFC schema", f.schema ?? "not stated", "bim-schema")}
        {row("Storeys", storeys(f.storeys), "bim-storeys")}
        {row("Exterior elements", count(f.exterior_elements), "bim-exterior")}
        {row("Interior elements", count(f.interior_elements), "bim-interior")}
        {row("Converter", `${p.converter ?? "not stated"} ${p.converter_version ?? ""}`.trim(), "bim-converter")}
        {row("Recorded", when(p.recorded_at))}
        {row("Provenance", present
          ? `${prov!.source_id} · ${prov!.method ?? "method not stated"}`
          : <span className="font-semibold text-signal-red">PROVENANCE MISSING</span>, "bim-provenance")}
      </dl>
      {(prov?.limitations ?? []).length > 0 && (
        <div className="mt-2" data-testid="bim-limitations">
          <p className={small}>Limitations of this model ({prov!.limitations!.length}):</p>
          {prov!.limitations!.map((l, i) => <p key={i} className={`${small} mt-1`} data-testid="bim-limitation">{l}</p>)}
        </div>
      )}
    </>
  );
}

export function BimBlock({ wspId, bim }: { wspId: string; bim: BimView }) {
  const [model, setModel] = useState<Model>({ state: "idle" });
  const [shown, setShown] = useState(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const current = bim.current;
  const others = bim.products.filter((p) => p.product_uid !== current?.product_uid);
  const dev = bim.development_data || current?.development_data === true;

  const show = () => {
    setShown(true);
    if (model.state === "ready" || model.state === "loading") return;        // read once: every fetch is an audited read
    setModel({ state: "loading" });
    loadBimModel(wspId, bim.tiles?.files ?? null)
      .then((m) => { if (alive.current) setModel({ state: "ready", ...m }); })
      .catch((err) => {
        if (!alive.current) return;
        setModel({ state: "error", requestId: err instanceof TwinApiError ? err.requestId : null,
          message: err instanceof TwinApiError && err.forbidden ? "The model files are available to the verified owner of the building only."
            : err instanceof Error ? err.message : "The model could not be read" });
      });
  };

  return (
    <div className="mt-3 border-t border-wire-800 pt-3" data-testid="bim-block">
      <div className="flex flex-wrap items-center gap-1">
        <h4 className="m-0 mr-1 text-[11px] uppercase tracking-[0.25em] text-slate-400">BIM model</h4>
        <Chip tone="cyan" title={bim.access}>Owner-only · not public</Chip>
        {dev && <span data-testid="bim-development-data"><Chip tone="amber" title={bim.development_note ?? undefined}>Development data</Chip></span>}
      </div>
      {current ? (
        <div data-testid="bim-current" data-product={current.product_uid}>
          <ProductFacts p={current} />
          {bim.tiles ? (
            <div className="mt-2">
              <button type="button" className={button} aria-expanded={shown} data-testid="bim-show-model" onClick={shown ? () => setShown(false) : show}>
                {shown ? "Hide BIM model" : "Show BIM model"}
              </button>
              {!shown && model.state === "idle" && <p className={`${small} mt-1`}>Reading the model files is recorded as an access to your records.</p>}
              {shown && model.state === "loading" && <div className="mt-2"><Spinner label="Reading the model files…" /></div>}
              {shown && model.state === "error" && (
                <div className="mt-2" data-testid="bim-model-error">
                  <ErrorNote title="The BIM model could not be shown" message={model.message} requestId={model.requestId} onRetry={() => { setModel({ state: "idle" }); setShown(false); }} />
                </div>
              )}
              {shown && model.state === "ready" && <BimModelPreview wires={model.wires} tileset={model.tileset} developmentData={dev} />}
            </div>
          ) : null}
        </div>
      ) : (
        <p className="m-0 mt-2 text-xs leading-relaxed text-slate-400" data-testid="bim-none">
          No accepted BIM model is on record for this building.{bim.configured === false ? " BIM ingestion is not configured on this instance." : ""}
        </p>
      )}
      {others.length > 0 && (
        <div className="mt-3" data-testid="bim-products">
          <p className={small}>Other submissions ({others.length}):</p>
          <ul className="m-0 mt-1 flex list-none flex-col gap-1.5 p-0">
            {others.map((p) => (
              <li key={p.product_uid} className="rounded border border-wire-800 px-2 py-1.5 text-xs" data-testid="bim-product" data-status={p.status}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <Chip tone={STATUS_TONE[p.status] ?? "neutral"}>{p.status}</Chip>
                  <span className="text-[11px] text-slate-400">{when(p.recorded_at)}</span>
                </div>
                {(p.reasons ?? []).map((r, i) => (
                  <p key={i} className="m-0 mt-1 text-[11px] leading-relaxed text-slate-300" data-testid="bim-product-reason">{r.message ?? r.code ?? "no reason stated"}</p>
                ))}
                {(p.status === "rejected" || p.status === "quarantined") && (p.reasons ?? []).length === 0 && (
                  <p className={`${small} mt-1`}>No reason was recorded.</p>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {bim.note && <p className={`${small} mt-2`}>{bim.note}</p>}
    </div>
  );
}
