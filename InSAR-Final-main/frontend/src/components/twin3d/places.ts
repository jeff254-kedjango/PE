/** Camera presets of the 3D view: one per county the twin covers (05 §4: pitch 60°, a dense urban viewport). */
export interface Place { key: "nairobi" | "mombasa" | "nakuru"; label: string; center: [number, number]; zoom: number }

export const PLACES: readonly Place[] = [
  { key: "nairobi", label: "Nairobi", center: [36.8219, -1.2864], zoom: 15.6 },
  { key: "mombasa", label: "Mombasa", center: [39.6682, -4.0547], zoom: 15.6 },
  { key: "nakuru", label: "Nakuru", center: [36.0722, -0.2876], zoom: 15.6 },
];
export const INITIAL_PITCH = 60;
export const INITIAL_BEARING = -20;
