/** Small pieces of the city workspace: collapsible cards, the legend swatch, the switch, icon buttons. No data. */
import { useId, type ReactNode } from "react";
import type { LegendItem, Swatch } from "../../lib/workspace/layers";

export function Chevron({ open, className = "" }: { open: boolean; className?: string }) {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" className={`shrink-0 transition-transform duration-150 motion-reduce:transition-none ${open ? "rotate-180" : ""} ${className}`}>
      <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/**
 * A card that can be collapsed to its title bar and expanded again. Collapsing is NOT closing: the card keeps its
 * place, its title and its state (the content stays mounted, hidden), and the title bar says what it holds.
 */
export function Card({ id, title, summary, collapsed, onToggle, children, tone = "plain" }: {
  id: string; title: string;
  /** Shown beside the title — what the card holds, so that a collapsed card still says something. */
  summary?: ReactNode;
  collapsed: boolean; onToggle: () => void; children: ReactNode; tone?: "plain" | "accent";
}) {
  const body = useId();
  return (
    <section data-testid={`card-${id}`} data-collapsed={collapsed ? "true" : "false"}
      className={`rounded-lg border bg-ink-900/95 ${tone === "accent" ? "border-signal-cyan/40" : "border-wire-800"}`}>
      <h2 className="m-0">
        <button type="button" onClick={onToggle} aria-expanded={!collapsed} aria-controls={body} data-testid={`card-${id}-toggle`}
          className="flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-left hover:bg-white/5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-signal-cyan">
          <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-slate-300">{title}</span>
          {summary && <span className="min-w-0 flex-1 truncate text-[11px] text-slate-400">{summary}</span>}
          {!summary && <span className="flex-1" />}
          <span className="sr-only">{collapsed ? "Expand" : "Collapse"}</span>
          <Chevron open={!collapsed} className="text-slate-400" />
        </button>
      </h2>
      <div id={body} hidden={collapsed} className="border-t border-wire-800 px-3 py-3">{children}</div>
    </section>
  );
}

/** An on/off switch (a real checkbox underneath: keyboard, screen readers and forms treat it as one). The label is
 *  the hit area — 44 × 40 px, larger than the switch drawn in it, so that it can be tapped. */
export function Switch({ checked, onChange, disabled, label, testId }: {
  checked: boolean; onChange: (v: boolean) => void; disabled?: boolean; label: string; testId?: string;
}) {
  return (
    <label className={`relative -mx-1 -my-2.5 inline-flex h-10 w-11 shrink-0 items-center justify-center ${disabled ? "cursor-not-allowed" : "cursor-pointer"}`}>
      <input type="checkbox" role="switch" className="peer sr-only" checked={checked} disabled={disabled} aria-label={label} data-testid={testId}
        onChange={(e) => onChange(e.target.checked)} />
      <span aria-hidden="true" className={[
        "relative block h-5 w-9 rounded-full border transition-colors motion-reduce:transition-none",
        "peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-signal-cyan",
        disabled ? "border-wire-700 bg-ink-800 opacity-50" : checked ? "border-signal-cyan bg-signal-cyan/80" : "border-wire-500 bg-ink-800",
      ].join(" ")}>
        <span className={[
          "absolute left-0.5 top-1/2 h-4 w-4 -translate-y-1/2 rounded-full transition-transform motion-reduce:transition-none",
          checked ? "translate-x-[0.9rem] bg-ink-950" : "translate-x-0 bg-slate-400",
        ].join(" ")} />
      </span>
    </label>
  );
}

/** The drawing of a legend entry: the same form the map uses (fill, line, dashed line, point, …). */
export function SwatchMark({ swatch }: { swatch: Swatch }) {
  const box = "inline-block h-3.5 w-6 shrink-0 rounded-[3px]";
  switch (swatch.kind) {
    case "fill":
      return <span aria-hidden="true" className={box} style={{ background: swatch.colour, border: `1px solid ${swatch.edge ?? "rgba(148,163,184,0.5)"}` }} />;
    case "hatch":
      return <span aria-hidden="true" className={box} style={{ border: `1px dashed ${swatch.edge}`,
        background: `repeating-linear-gradient(135deg, ${swatch.colour} 0 3px, ${swatch.edge} 3px 4px)` }} />;
    case "gradient":
      return <span aria-hidden="true" className="inline-block h-3.5 w-12 shrink-0 rounded-[3px] border border-slate-500/40"
        style={{ background: `linear-gradient(90deg, ${swatch.colours.join(", ")})` }} />;
    case "outline":
      return <span aria-hidden="true" className={box} style={{ border: `2px solid ${swatch.colour}` }} />;
    case "point":
      return <span aria-hidden="true" className="inline-grid h-3.5 w-6 shrink-0 place-items-center">
        <span className="h-2.5 w-2.5 rounded-full" style={{ background: swatch.colour, border: `1.5px solid ${swatch.edge ?? "#fff"}` }} /></span>;
    case "ring":
      return <span aria-hidden="true" className="inline-grid h-3.5 w-6 shrink-0 place-items-center">
        <span className="h-3 w-3 rounded-full" style={{ border: `2px solid ${swatch.colour}` }} /></span>;
    default: {
      const width = swatch.width ?? 2;
      const dash = swatch.kind === "dash" ? "5 3" : swatch.kind === "dot" ? "1 3" : undefined;
      const casing = swatch.kind === "line" ? swatch.casing : undefined;
      return (
        <svg aria-hidden="true" width="24" height="14" viewBox="0 0 24 14" className="shrink-0">
          {casing && <line x1="1" y1="7" x2="23" y2="7" stroke={casing} strokeWidth={width + 2} strokeLinecap="round" />}
          <line x1="1" y1="7" x2="23" y2="7" stroke={swatch.colour} strokeWidth={width} strokeDasharray={dash} strokeLinecap={dash ? "butt" : "round"} />
        </svg>
      );
    }
  }
}

export function LegendList({ items, testId }: { items: LegendItem[]; testId?: string }) {
  if (items.length === 0) return null;
  return (
    <ul className="m-0 flex list-none flex-col gap-1 p-0" data-testid={testId}>
      {items.map((it) => (
        <li key={it.label} className="flex items-start gap-2 text-xs leading-snug text-slate-300">
          <span className="mt-px"><SwatchMark swatch={it.swatch} /></span><span>{it.label}</span>
        </li>
      ))}
    </ul>
  );
}

/** A square icon button with an accessible name and a tooltip. `pressed` makes it a toggle. */
export function IconButton({ label, onClick, pressed, children, testId, disabled, className = "" }: {
  label: string; onClick: () => void; pressed?: boolean; children: ReactNode; testId?: string; disabled?: boolean; className?: string;
}) {
  return (
    <button type="button" onClick={onClick} aria-label={label} title={label} aria-pressed={pressed} data-testid={testId} disabled={disabled}
      className={[
        "grid h-9 min-w-9 place-items-center rounded-md border px-2 text-xs transition-[color,background-color,border-color,transform] duration-150 motion-reduce:transition-none enabled:active:scale-95 motion-reduce:enabled:active:scale-100 max-lg:h-10 max-lg:min-w-10",
        "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-signal-cyan disabled:cursor-not-allowed disabled:opacity-40",
        pressed ? "border-signal-cyan bg-signal-cyan/15 text-signal-cyan" : "border-wire-600 bg-ink-900/90 text-slate-200 hover:border-signal-cyan hover:text-white",
        className,
      ].join(" ")}>
      {children}
    </button>
  );
}

const ICONS = {
  layers: "M12 3 2 8l10 5 10-5-10-5Zm-8.5 9L12 16.5 20.5 12M3.5 16 12 20.5 20.5 16",
  expand: "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
  shrink: "M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5",
  info: "M12 8h.01M11 12h1v5h1M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Z",
  panel: "M4 5h16v14H4zM14 5v14",
  close: "M6 6l12 12M18 6 6 18",
  menu: "M4 7h16M4 12h16M4 17h16",
  building: "M5 21V5l7-2v18M12 9l7 2v10M3 21h18M8 8v.01M8 12v.01M8 16v.01M15.5 14v.01M15.5 17.5v.01",
  area: "M4 20V10M10 20V4M16 20v-7M22 20H2",
  sun: "M12 4V2M12 22v-2M4 12H2M22 12h-2M5.6 5.6 4.2 4.2M19.8 19.8l-1.4-1.4M5.6 18.4l-1.4 1.4M19.8 4.2l-1.4 1.4M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10Z",
} as const;

export function Icon({ name, size = 16 }: { name: keyof typeof ICONS; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round">
      <path d={ICONS[name]} />
    </svg>
  );
}
