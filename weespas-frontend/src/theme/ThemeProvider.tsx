// Boots and synchronises the theme. Outermost in App.tsx: it needs no auth, no router and no query
// client, and it renders its children untouched — a theme switch re-renders only the components
// that call useTheme(), never the tree.
import React, { useEffect, useLayoutEffect } from 'react';
import { THEME_STORAGE_KEY, applyTheme, parseTheme, readStoredTheme } from './theme';

const ThemeProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  // The pre-paint script in index.html normally got here first; this covers every other entry
  // (tests, a host page without the script) before the browser paints.
  useLayoutEffect(() => {
    applyTheme(readStoredTheme());
  }, []);

  // Another tab changed (or cleared) the preference.
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key !== null && event.key !== THEME_STORAGE_KEY) return;
      applyTheme(event.key === null ? readStoredTheme() : parseTheme(event.newValue));
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  return <>{children}</>;
};

export default ThemeProvider;
