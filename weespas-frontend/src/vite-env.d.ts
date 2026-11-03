/// <reference types="vite/client" />

declare global {
  interface ImportMetaEnv {
    readonly VITE_API_BASE_URL?: string;
    readonly VITE_MEDIA_ORIGINS?: string;
  }

  interface ImportMeta {
    readonly env: ImportMetaEnv;
  }
}
