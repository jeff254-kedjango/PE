// CesiumJS side of the M6 renderer comparison. Same tileset URL, same terrain tiles, same session as the twin client;
// the camera is driven by the bench driver through window.__bench (the contract both renderers implement).
/* global Cesium */
(async () => {
  const token = new URLSearchParams(location.hash.slice(1)).get('wt');
  const headers = { Authorization: `Bearer ${token}` };
  const api = (p) => `/twin-api${p}`;
  const scene3d = await (await fetch(api('/v1/3d'), { headers })).json();
  Cesium.Ion.defaultAccessToken = undefined;

  // ---- terrain: the twin API's Terrarium tiles (zoom min..max, Web Mercator XYZ), resampled to Cesium heightmaps ----
  const T = scene3d.terrain;
  const extents = Object.values(T.counties || {}).map((c) => c.extent);
  const decoded = new Map();
  const tileBox = (z, x, y) => { const n = 2 ** z, lat = (yy) => Math.atan(Math.sinh(Math.PI * (1 - 2 * yy / n))) * 180 / Math.PI; return [x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y)]; };
  function terrarium(z, x, y) {
    const key = `${z}/${x}/${y}`;
    if (!decoded.has(key)) {
      decoded.set(key, (async () => {
        const [w, s, e, n] = tileBox(z, x, y);
        if (!extents.some((b) => b[0] <= e && b[2] >= w && b[1] <= n && b[3] >= s)) return null;
        const r = await fetch(api(T.tiles.replace('{z}', z).replace('{x}', x).replace('{y}', y)), { headers });
        if (!r.ok) return null;
        const bmp = await createImageBitmap(await r.blob());
        const c = new OffscreenCanvas(256, 256), g = c.getContext('2d', { willReadFrequently: true });
        g.drawImage(bmp, 0, 0);
        const px = g.getImageData(0, 0, 256, 256).data, out = new Float32Array(256 * 256);
        for (let i = 0; i < out.length; i++) out[i] = px[i * 4] * 256 + px[i * 4 + 1] + px[i * 4 + 2] / 256 - 32768;
        return out;
      })());
    }
    return decoded.get(key);
  }
  const SIZE = 33;
  const terrain = T.available ? new Cesium.CustomHeightmapTerrainProvider({
    width: SIZE, height: SIZE, tilingScheme: new Cesium.WebMercatorTilingScheme(),
    callback: async (x, y, level) => {
      const out = new Float32Array(SIZE * SIZE);
      if (level < T.min_zoom) return out;
      const z = Math.min(level, T.max_zoom), d = level - z;
      const src = await terrarium(z, x >> d, y >> d);
      if (!src) return out;
      const scale = 1 / 2 ** d, ox = (x - ((x >> d) << d)) * scale, oy = (y - ((y >> d) << d)) * scale;
      for (let j = 0; j < SIZE; j++) {
        for (let i = 0; i < SIZE; i++) {
          const u = Math.min(255, (ox + (i / (SIZE - 1)) * scale) * 255), v = Math.min(255, (oy + (j / (SIZE - 1)) * scale) * 255);
          const u0 = Math.floor(u), v0 = Math.floor(v), u1 = Math.min(255, u0 + 1), v1 = Math.min(255, v0 + 1), fu = u - u0, fv = v - v0;
          out[j * SIZE + i] = (src[v0 * 256 + u0] * (1 - fu) + src[v0 * 256 + u1] * fu) * (1 - fv) + (src[v1 * 256 + u0] * (1 - fu) + src[v1 * 256 + u1] * fu) * fv;
        }
      }
      return out;
    },
  }) : undefined;

  const viewer = new Cesium.Viewer('scene', {
    baseLayer: false, baseLayerPicker: false, geocoder: false, homeButton: false, sceneModePicker: false, navigationHelpButton: false,
    animation: false, timeline: false, fullscreenButton: false, infoBox: false, selectionIndicator: false, skyBox: false, skyAtmosphere: false,
    terrainProvider: terrain, requestRenderMode: false, msaaSamples: 1,
  });
  const scene = viewer.scene;
  scene.globe.baseColor = Cesium.Color.fromCssColorString('#0b0f14');
  scene.backgroundColor = Cesium.Color.fromCssColorString('#0b0f14');
  scene.globe.depthTestAgainstTerrain = true;
  viewer.resolutionScale = 1;
  const FOVY = 36.87 * Math.PI / 180;                       // MapLibre's vertical field of view
  const fit = () => { const a = scene.canvas.clientWidth / scene.canvas.clientHeight; scene.camera.frustum.fov = a > 1 ? 2 * Math.atan(Math.tan(FOVY / 2) * a) : FOVY; };
  fit();

  // the starting place (`?at=lon,lat,zoom`), looked at like the twin client's camera, on the terrain surface
  const at = (new URLSearchParams(location.search).get('at') || '').split(',').map(Number);
  let startGround = 0;
  const setCamera = ({ center, zoom, pitch, bearing }, groundM) => {
    fit();
    const lat = center[1] * Math.PI / 180;
    const range = (0.5 * scene.canvas.clientHeight / Math.tan(FOVY / 2)) * (40075016.686 * Math.cos(lat) / (512 * 2 ** zoom));
    scene.camera.lookAt(Cesium.Cartesian3.fromDegrees(center[0], center[1], groundM),
      new Cesium.HeadingPitchRange(bearing * Math.PI / 180, -(90 - pitch) * Math.PI / 180, range));
    scene.camera.lookAtTransform(Cesium.Matrix4.IDENTITY);
  };
  if (at.length >= 2 && at.every(Number.isFinite)) {
    if (terrain) {
      try { startGround = (await Cesium.sampleTerrainMostDetailed(terrain, [Cesium.Cartographic.fromDegrees(at[0], at[1])]))[0].height || 0; } catch { startGround = 0; }
    }
    setCamera({ center: [at[0], at[1]], zoom: at[2] || 15.78, pitch: 60, bearing: -20 }, startGround);
  }

  const tileset = await Cesium.Cesium3DTileset.fromUrl(new Cesium.Resource({ url: api(scene3d.buildings.tileset), headers }), { maximumScreenSpaceError: 16 });
  tileset.style = new Cesium.Cesium3DTileStyle({ color: { conditions: [["${height_kind} === 'source_reported'", "color('#d6aa60')"], ['true', "color('#788696')"]] } });
  scene.primitives.add(tileset);
  const errors = [];
  tileset.tileFailed.addEventListener((e) => errors.push(String(e.message || e)));
  let selected = null;

  window.__bench = {
    renderer: `CesiumJS ${Cesium.VERSION}`,
    // the camera of the twin client: centre, zoom (512-px Web Mercator tiles), pitch from the nadir, bearing
    setCamera, ground: () => startGround,
    settled: () => tileset.tilesLoaded && scene.globe.tilesLoaded,
    stats: () => ({ tiles_drawn: tileset.statistics.selected, buildings_in_view: tileset.statistics.numberOfFeaturesSelected,
                    tiles_loaded: tileset.statistics.numberOfTilesWithContentReady, failed: errors.length, mesh_mb: +(tileset.totalMemoryUsageInBytes / 1e6).toFixed(1) }),
    pickAt: (x, y) => { const f = scene.pick(new Cesium.Cartesian2(x, y)); return f && f.getProperty ? (f.getProperty('building_ref') || f.getProperty('candidate_id')) : null; },
    describe: (x, y) => { const f = scene.pick(new Cesium.Cartesian2(x, y)); return f && f.getProperty ? Object.fromEntries(f.getPropertyIds().map((k) => [k, f.getProperty(k)])) : null; },
    select: (x, y) => {
      const f = scene.pick(new Cesium.Cartesian2(x, y));
      if (selected) selected.color = Cesium.Color.WHITE;
      selected = f && f.getProperty ? f : null;
      if (selected) selected.color = Cesium.Color.fromCssColorString('#22d3ee');
      scene.requestRender();
      return selected ? (selected.getProperty('building_ref') || selected.getProperty('candidate_id')) : null;
    },
  };
  // 05 P-07, as in the twin client: the mark is set when the terrain and the buildings of the view are drawn
  const usable = () => {
    if (tileset.tilesLoaded && scene.globe.tilesLoaded && tileset.statistics.selected > 0) { performance.mark('twin:3d-usable'); return; }
    requestAnimationFrame(usable);
  };
  requestAnimationFrame(usable);
})().catch((e) => { window.__benchError = String(e && e.stack || e); });
