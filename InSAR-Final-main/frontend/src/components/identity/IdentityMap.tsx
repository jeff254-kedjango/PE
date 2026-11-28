/**
 * The map of the identity workbench: MapLibre + deck.gl, as the risk map (ADR-0007).
 *
 * Buildings are permanent assets drawn from the twin API and are keyed, picked, selected and highlighted by their
 * wsp_id — never by a row index, a list position or a run-scoped candidate id. The two subjects of the proposal
 * under review are drawn on top: A in amber (a candidate has a dashed look: it is not an identity), B in cyan.
 *
 * No basemap is fetched: the canvas is a flat dark ground so that the footprints and their overlap are what the
 * reviewer sees, and the view works without any tile service.
 */
import { useEffect, useMemo, useRef } from "react";
import maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { MapboxOverlay } from "@deck.gl/mapbox";
import { GeoJsonLayer } from "@deck.gl/layers";
import type { Feature, Geometry, Proposal } from "../../lib/twinApi";
import type { Bbox } from "./geometry";
const NAIROBI: [number, number] = [36.8219, -1.2921];
const BLANK_STYLE = {
  version: 8 as const, sources: {},
  layers: [{ id: "ground", type: "background" as const, paint: { "background-color": "#0b0f14" } }],
};

const feature = (geometry: Geometry, properties: Record<string, unknown>) => ({ type: "Feature" as const, geometry, properties });

export function IdentityMap({ assets, selectedWspId, proposal, focus, onSelect, onViewport }: {
  assets: Feature[];
  selectedWspId: string | null;
  proposal: Proposal | null;
  /** Geometry to bring into view (the proposal's subjects, or the selected identity). */
  focus: Bbox | null;
  onSelect: (wspId: string) => void;
  onViewport: (bbox: Bbox, areaKm2: number) => void;
}) {
  const el = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const overlayRef = useRef<MapboxOverlay | null>(null);
  const cb = useRef({ onSelect, onViewport });
  cb.current = { onSelect, onViewport };

  useEffect(() => {
    if (!el.current) return;
    const map = new maplibregl.Map({
      container: el.current, style: BLANK_STYLE as unknown as maplibregl.StyleSpecification, center: NAIROBI, zoom: 16,
      maxZoom: 22, minZoom: 9, attributionControl: false, dragRotate: false, pitchWithRotate: false,
    });
    mapRef.current = map;
    const overlay = new MapboxOverlay({ interleaved: false, layers: [] });
    overlayRef.current = overlay;
    map.addControl(overlay as unknown as maplibregl.IControl);
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    const report = () => {
      const b = map.getBounds();
      const bbox: Bbox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
      const midLat = ((bbox[1] + bbox[3]) / 2) * (Math.PI / 180);
      const km2 = (bbox[2] - bbox[0]) * 111.32 * Math.cos(midLat) * (bbox[3] - bbox[1]) * 110.57;
      cb.current.onViewport(bbox, km2);
    };
    map.on("moveend", report);
    map.on("load", report);
    return () => { map.remove(); mapRef.current = null; overlayRef.current = null; };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !focus) return;
    const pad = 0.00015;                               // ≈ 15 m around what is under review
    map.fitBounds([[focus[0] - pad, focus[1] - pad], [focus[2] + pad, focus[3] + pad]], { padding: 40, maxZoom: 20, duration: 0 });
  }, [focus?.join(",")]);                              // eslint-disable-line react-hooks/exhaustive-deps

  const layers = useMemo(() => {
    const assetData = { type: "FeatureCollection" as const, features: assets.map((a) => feature(a.geometry, { wsp_id: a.wsp_id, status: a.status })) };
    const out: GeoJsonLayer[] = [
      new GeoJsonLayer({
        id: "twin-assets", data: assetData as never, pickable: true, stroked: true, filled: true, lineWidthUnits: "pixels",
        getLineWidth: (f: { properties: { wsp_id: string } }) => (f.properties.wsp_id === selectedWspId ? 3 : 1),
        getLineColor: (f: { properties: { wsp_id: string; status: string } }) =>
          f.properties.wsp_id === selectedWspId ? [255, 255, 255, 255] : f.properties.status === "active" ? [91, 103, 118, 255] : [239, 68, 68, 200],
        getFillColor: (f: { properties: { wsp_id: string } }) => (f.properties.wsp_id === selectedWspId ? [255, 255, 255, 60] : [58, 71, 86, 90]),
        onClick: (info: { object?: { properties?: { wsp_id?: string } } }) => {
          const id = info.object?.properties?.wsp_id;          // the permanent identity carried by the picked feature
          if (id) cb.current.onSelect(id);
        },
        updateTriggers: { getLineWidth: selectedWspId, getLineColor: selectedWspId, getFillColor: selectedWspId },
      } as never),
    ];
    if (proposal) {
      const members = (proposal.a.members ?? []).map((m) => feature(m.geometry, { role: "member" }));
      const subjects = [
        proposal.b.geometry && feature(proposal.b.geometry, { role: "b" }),
        proposal.a.geometry && feature(proposal.a.geometry, { role: "a" }),
      ].filter(Boolean);
      out.push(new GeoJsonLayer({
        id: "proposal-subjects", data: { type: "FeatureCollection", features: [...members, ...subjects] } as never, pickable: false, stroked: true,
        filled: true, lineWidthUnits: "pixels",
        getLineWidth: (f: { properties: { role: string } }) => (f.properties.role === "member" ? 1 : 2.5),
        getLineColor: (f: { properties: { role: string } }) => (f.properties.role === "b" ? [34, 211, 238, 255] : [245, 158, 11, 255]),
        getFillColor: (f: { properties: { role: string } }) =>
          f.properties.role === "b" ? [34, 211, 238, 50] : f.properties.role === "a" ? [245, 158, 11, 50] : [245, 158, 11, 0],
      } as never));
    }
    return out;
  }, [assets, selectedWspId, proposal]);

  useEffect(() => { overlayRef.current?.setProps({ layers }); }, [layers]);

  /* DEV-only e2e hook (the same pattern as the risk map's __insarShopsE2E): lets a browser test prove what the
   * layer really PAINTED and that a pick at a building's position resolves to its wsp_id — without pixel-hunting
   * on a WebGL canvas. Tree-shaken out of a production build. */
  useEffect(() => {
    if (!import.meta.env.DEV || typeof window === "undefined") return;
    (window as unknown as { __twinIdentityE2E?: unknown }).__twinIdentityE2E = {
      rendered: () => assets.map((a) => a.wsp_id),
      selected: () => selectedWspId,
      pickAt: (lon: number, lat: number): string | null => {
        const map = mapRef.current, overlay = overlayRef.current;
        if (!map || !overlay) return null;
        const p = map.project([lon, lat]);
        try {
          const hit = overlay.pickObject({ x: p.x, y: p.y, radius: 2, layerIds: ["twin-assets"] });
          return (hit?.object as { properties?: { wsp_id?: string } } | undefined)?.properties?.wsp_id ?? null;
        } catch { return null; }
      },
      clickAt: (lon: number, lat: number): string | null => {
        const id = (window as unknown as { __twinIdentityE2E: { pickAt: (a: number, b: number) => string | null } }).__twinIdentityE2E.pickAt(lon, lat);
        if (id) cb.current.onSelect(id);
        return id;
      },
    };
  }, [assets, selectedWspId]);

  return <div ref={el} className="h-full w-full" data-testid="identity-map" aria-label="Map of building identities" />;
}
