/**
 * The InSAR study area as deck.gl layers, made from the hook's plain descriptor (insarOverlay.ts). This module imports
 * deck.gl and therefore belongs to the map's chunk (WorkspaceMap) — never to the workspace's first chunk.
 *
 * Layer ids are part of the client's contract (tooltips, the e2e hooks, the commerce shops check): block-overlay,
 * buildings-3d, watch-overlay, reference-ring, reference-label, shop-pins, shop-confirmed-shield.
 */
import { PolygonLayer, ScatterplotLayer, SolidPolygonLayer, TextLayer } from "@deck.gl/layers";
import { SHOP_PIN, SHOP_PIN_CONFIRMED, velocityToRGBA } from "../../lib/workspace/insarPaint";
import type { InsarOverlay, ShopPin } from "./insarOverlay";

export function insarDeckLayers(o: InsarOverlay | null): unknown[] {
  if (!o) return [];
  const shops = o.shops ?? [];
  return [
      // block summary: a flat choropleth on the ground, coloured by the block's worst velocity
      ...(o.blocks ? [
        new PolygonLayer({
          id: "block-overlay", data: o.blocks,
          getPolygon: (d: { polygon: [number, number, number][] }) => d.polygon,
          getFillColor: (d: { worstVelocity: number }) => {
            const [r, g, b] = velocityToRGBA(d.worstVelocity, 1);
            return [r, g, b, 90] as [number, number, number, number];
          },
          getLineColor: [71, 85, 105, 200], getLineWidth: 1, lineWidthUnits: "pixels",
          stroked: true, filled: true, extruded: false, pickable: true, positionFormat: "XYZ",
          parameters: { depthTest: false }, updateTriggers: { getFillColor: [o.blocks] },
        } as never),
      ] : []),

      ...(o.buildings ? [
        new SolidPolygonLayer({
          id: "buildings-3d",
          data: {
            length: o.count, startIndices: o.startIndices,
            attributes: {
              getPolygon: { value: o.positions, size: 3 },
              getElevation: { value: o.elevation, size: 1 },
              // normalized: true maps the uint8 0..255 values to 0..1 in the shader
              getFillColor: { value: o.fillColor, size: 4, normalized: true },
            },
          },
          _normalize: false, positionFormat: "XYZ", extruded: true, wireframe: false, pickable: true,
          material: { ambient: 0.55, diffuse: 0.6, shininess: 12 },
          updateTriggers: { getFillColor: o.colorVersion, getPolygon: o.driftVersion },
          onClick: (info: { index?: number }) => {
            if (typeof info.index === "number" && info.index >= 0) { o.onSelect(info.index); return true; }
            return false;
          },
          autoHighlight: false, parameters: { depthTest: true, depthMask: true }, getLineColor: [0, 0, 0, 0],
        } as never),
      ] : []),

      // WATCH cohort: an amber outline around every MIXED_SIGNAL building, at roof level. Amber (never red) — it
      // reads as "watch", not "confirmed threat". Non-pickable so clicks reach the building.
      ...(o.watch ? [
        new PolygonLayer({
          id: "watch-overlay", data: o.watch,
          getPolygon: (d: { polygon: [number, number, number][] }) => d.polygon,
          stroked: true, filled: false, extruded: false, positionFormat: "XYZ",
          getLineColor: [251, 191, 36, 240], getLineWidth: 2, lineWidthUnits: "pixels", pickable: false,
          parameters: { depthTest: false }, updateTriggers: { getPolygon: [o.watch] },
        } as never),
      ] : []),

      // the InSAR reference point (⚓): the stable anchor every velocity is measured against. Like every other layer
      // here it is in the list only while it is on — "off" leaves no (empty) layer behind on the map.
      ...(o.reference.length ? [
      new ScatterplotLayer({
        id: "reference-ring", data: o.reference, getPosition: (d: { position: [number, number, number] }) => d.position,
        getRadius: 9, radiusUnits: "pixels", stroked: true, filled: false,
        getLineColor: [2, 132, 199, 255], getLineWidth: 2.5, lineWidthUnits: "pixels", pickable: true, parameters: { depthTest: false },
      } as never),
      new TextLayer({
        id: "reference-label", data: o.reference, getPosition: (d: { position: [number, number, number] }) => d.position,
        getText: () => "⚓", getSize: 16, sizeUnits: "pixels", getColor: [2, 132, 199, 255],
        getTextAnchor: "middle", getAlignmentBaseline: "center", parameters: { depthTest: false }, pickable: true,
      } as never),
      ] : []),

      // shop pins: a dot on each shop's footprint; amber (off the data ramp). Clicking selects its building.
      ...(o.shops ? [
        new ScatterplotLayer({
          id: "shop-pins", data: shops, getPosition: (d: ShopPin) => d.position,
          getRadius: 6, radiusUnits: "pixels", radiusMinPixels: 4, stroked: true, filled: true,
          getFillColor: (d: ShopPin) => {
            const [r, g, b] = d.shop.confirmed ? SHOP_PIN_CONFIRMED : SHOP_PIN;
            return [r, g, b, 230] as [number, number, number, number];
          },
          getLineColor: [12, 15, 20, 255], getLineWidth: 1, lineWidthUnits: "pixels", pickable: true, parameters: { depthTest: false },
          onClick: (info: { object?: ShopPin }) => { if (info.object) { o.onShop(info.object); return true; } return false; },
          updateTriggers: { getFillColor: [shops] },
        } as never),
        // shield glyph over CONFIRMED shops only — the ground-assessed-provenance mark (NOT a safety claim)
        new TextLayer({
          id: "shop-confirmed-shield", data: shops.filter((p) => p.shop.confirmed), getPosition: (d: ShopPin) => d.position,
          getText: () => "🛡", getSize: 13, sizeUnits: "pixels",
          getColor: [SHOP_PIN_CONFIRMED[0], SHOP_PIN_CONFIRMED[1], SHOP_PIN_CONFIRMED[2], 255] as [number, number, number, number],
          getPixelOffset: [0, -11], getTextAnchor: "middle", getAlignmentBaseline: "center",
          parameters: { depthTest: false }, pickable: false, updateTriggers: { getPosition: [shops] },
        } as never),
      ] : []),
  ];
}
