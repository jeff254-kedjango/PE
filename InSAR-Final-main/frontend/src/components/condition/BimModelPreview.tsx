/**
 * The owner's BIM model, drawn in the panel: an orthographic (axonometric) WIREFRAME of the decoded triangles of
 * shell.glb and interior.glb — exterior shell and interior in different colours and line styles, the interior can be
 * hidden, the view can be turned. It is a drawing of the converted file as the owner submitted it: not a survey, not
 * placed on the map, no hidden-line removal.
 */
import { useMemo, useState } from "react";
import { previewPaths, type BimTileset, type BimWire } from "../../lib/condition/bimGlb";
import { Chip } from "../identity/ui";

export const BIM_MODEL_LABEL = "Owner BIM model — owner-only, not surveyed";
const STYLE = {
  shell: { stroke: "#22d3ee", dash: undefined, name: "Exterior shell" },
  interior: { stroke: "#c4b5fd", dash: "3 2", name: "Interior" },
} as const;

const button = "rounded border border-wire-600 px-2 py-0.5 text-xs text-slate-200 hover:border-signal-cyan focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan";

export function BimModelPreview({ wires, tileset, developmentData }: { wires: BimWire[]; tileset: BimTileset; developmentData: boolean }) {
  const [azimuth, setAzimuth] = useState(30);
  const [showInterior, setShowInterior] = useState(true);
  const hasInterior = wires.some((w) => w.elementClass === "interior");
  const preview = useMemo(
    () => previewPaths(wires.filter((w) => showInterior || w.elementClass !== "interior"), { azimuthDeg: azimuth, fit: wires }),
    [wires, azimuth, showInterior]);
  const omitted = wires.reduce((s, w) => s + w.omitted, 0);
  const [e, n, u] = preview.extent;

  return (
    <div className="mt-2 rounded border border-wire-800 p-2" data-testid="bim-preview" data-azimuth={azimuth} data-interior={hasInterior ? (showInterior ? "shown" : "hidden") : "none"}>
      <div className="flex flex-wrap items-center gap-1">
        <span className="text-xs font-semibold text-slate-200" data-testid="bim-model-label">{BIM_MODEL_LABEL}</span>
        {developmentData && <Chip tone="amber">Development data</Chip>}
      </div>
      <svg viewBox={`0 0 ${preview.width} ${preview.height}`} role="img" aria-label={`${BIM_MODEL_LABEL}: wireframe drawing`}
        className="mt-2 block w-full rounded bg-black/30" data-testid="bim-preview-svg">
        {preview.paths.map((p) => (
          <path key={p.elementClass} d={p.d} fill="none" stroke={STYLE[p.elementClass].stroke} strokeDasharray={STYLE[p.elementClass].dash}
            strokeWidth={p.elementClass === "shell" ? 1 : 0.7} strokeLinecap="round" vectorEffect="non-scaling-stroke"
            data-testid={`bim-preview-${p.elementClass}`} data-edges={p.edges} />
        ))}
      </svg>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-slate-300">
        {wires.map((w) => (
          <span key={w.elementClass} className="inline-flex items-center gap-1" data-testid={`bim-legend-${w.elementClass}`}>
            <svg width="18" height="6" aria-hidden="true"><line x1="0" y1="3" x2="18" y2="3" stroke={STYLE[w.elementClass].stroke} strokeDasharray={STYLE[w.elementClass].dash} strokeWidth="1.5" /></svg>
            {STYLE[w.elementClass].name} · {w.elements} element{w.elements === 1 ? "" : "s"} · {w.triangles} triangles
          </span>
        ))}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <button type="button" className={button} onClick={() => setAzimuth((a) => (a + 330) % 360)} data-testid="bim-rotate-left">Turn left</button>
        <button type="button" className={button} onClick={() => setAzimuth((a) => (a + 30) % 360)} data-testid="bim-rotate-right">Turn right</button>
        {hasInterior && (
          <button type="button" className={button} aria-pressed={!showInterior} onClick={() => setShowInterior((v) => !v)} data-testid="bim-interior-toggle">
            {showInterior ? "Hide interior" : "Show interior"}
          </button>
        )}
      </div>
      <p className="m-0 mt-2 text-[11px] leading-relaxed text-slate-400" data-testid="bim-preview-note">
        Wireframe drawing of the converted file (orthographic, no hidden-line removal), about {e.toFixed(1)} m east–west × {n.toFixed(1)} m north–south × {u.toFixed(1)} m high.
        Model origin as the file declares it: {tileset.origin[0].toFixed(5)}, {tileset.origin[1].toFixed(5)}
        {tileset.heightReference ? ` · heights: ${tileset.heightReference.replace(/_/g, " ")}` : ""}. Position and heights are the file’s own and are not checked against a survey. It is not drawn on the map.
        {omitted > 0 ? ` ${omitted} edges are not drawn (the drawing is limited in size).` : ""}
      </p>
    </div>
  );
}
