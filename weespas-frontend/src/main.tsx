// src/main.tsx
import React from 'react';
import ReactDOM from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import App from './App';

/* Global styles — order matters: tokens → reset → type → utils → animations → interactions → theme.
   The Sunset theme (after variables.css, which it re-points under :root[data-theme="sunset"]) and
   its generated surface scopes come last: their element-level rules must follow the reset. */
import './styles/variables.css';
import './styles/reset.css';
import './styles/typography.css';
import './styles/utilities.css';
import './styles/animations.css';
import './styles/interactions.css';
import './styles/theme-sunset.css';
import './styles/theme-sunset.scopes.css';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 1000 * 60 * 2,
      gcTime: 1000 * 60 * 15,
      refetchOnWindowFocus: false,
      retry: 1
    }
  }
});

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  </React.StrictMode>,
);
