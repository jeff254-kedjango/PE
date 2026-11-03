// src/components/map/PropertyMap.tsx
import React, { useEffect, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import { Property } from '../../types/propertyApi';
import { buildPropertyPopup } from './popupContent';
import './PropertyMap.css';

// Fix Leaflet's default icon paths (broken by bundlers)
import markerIcon2x from 'leaflet/dist/images/marker-icon-2x.png';
import markerIcon from 'leaflet/dist/images/marker-icon.png';
import markerShadow from 'leaflet/dist/images/marker-shadow.png';

delete (L.Icon.Default.prototype as unknown as Record<string, unknown>)._getIconUrl;
L.Icon.Default.mergeOptions({
  iconRetinaUrl: markerIcon2x,
  iconUrl: markerIcon,
  shadowUrl: markerShadow,
});

interface PropertyMapProps {
  properties: Property[];
  onSelect: (property: Property) => void;
  loading: boolean;
  center?: [number, number];
  /** Reveal-gated "Get directions" from a pin. Opens the chooser (M-Pesa) when the
   *  user has no active window, then the device's map app. Omit to hide the button. */
  onGetDirections?: (property: Property) => void;
}

const DEFAULT_CENTER: [number, number] = [-1.2921, 36.8219]; // Nairobi
const DEFAULT_ZOOM = 12;

const PropertyMap: React.FC<PropertyMapProps> = ({ properties, onSelect, loading, center, onGetDirections }) => {
  const mapContainerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<L.Map | null>(null);
  const markersRef = useRef<L.LayerGroup | null>(null);

  // Initialize map
  useEffect(() => {
    if (!mapContainerRef.current || mapRef.current) return;

    const map = L.map(mapContainerRef.current, {
      center: center ?? DEFAULT_CENTER,
      zoom: DEFAULT_ZOOM,
      zoomControl: true,
      attributionControl: true,
    });

    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
      maxZoom: 19,
    }).addTo(map);

    markersRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;

    // Cleanup on unmount
    return () => {
      map.remove();
      mapRef.current = null;
      markersRef.current = null;
    };
  }, []);

  // Update center when it changes
  useEffect(() => {
    if (!mapRef.current || !center) return;
    mapRef.current.setView(center, mapRef.current.getZoom());
  }, [center]);

  // Update markers when properties change
  useEffect(() => {
    if (!mapRef.current || !markersRef.current) return;

    markersRef.current.clearLayers();

    // Resolve coordinates: top-level (from list endpoint) or nested in address (from detail endpoint)
    const resolveCoords = (p: Property) => ({
      lat: p.latitude ?? p.address?.latitude,
      lng: p.longitude ?? p.address?.longitude,
    });

    const validProperties = properties.filter((p) => {
      const { lat, lng } = resolveCoords(p);
      return lat != null && lng != null;
    });

    if (validProperties.length === 0) return;

    const bounds = L.latLngBounds([]);

    validProperties.forEach((property) => {
      const { lat, lng } = resolveCoords(property);
      const latlng = L.latLng(lat!, lng!);
      bounds.extend(latlng);

      // The popup is built as DOM nodes (see popupContent.ts), never as an HTML string:
      // Leaflet parses a string as HTML, which made every listing field in it a script-
      // injection point. Passing a function builds the popup only when its pin is opened;
      // the buttons are wired when they are created, so there is nothing to look up later.
      const marker = L.marker(latlng)
        .bindPopup(() => buildPropertyPopup(property, { onSelect, onGetDirections }), {
          maxWidth: 260,
          minWidth: 200,
          className: 'map-popup-container',
          closeButton: true,
        });

      markersRef.current!.addLayer(marker);
    });

    // Fit map to show all markers
    if (bounds.isValid()) {
      if (validProperties.length === 1) {
        mapRef.current.setView(bounds.getCenter(), 15);
      } else {
        mapRef.current.fitBounds(bounds, { padding: [40, 40], maxZoom: 15 });
      }
    }
  }, [properties, onSelect, onGetDirections]);

  if (loading) {
    return (
      <div className="property-map property-map--loading">
        <div className="property-map__skeleton">
          <div className="property-map__skeleton-pulse" />
          <p>Loading map...</p>
        </div>
      </div>
    );
  }

  return (
    <div className="property-map">
      <div ref={mapContainerRef} className="property-map__container" />
      {properties.length === 0 && (
        <div className="property-map__empty">
          <p>No properties to display on the map</p>
        </div>
      )}
    </div>
  );
};

export default PropertyMap;
