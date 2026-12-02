/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_ZORO_PORT?: string;
  readonly VITE_ZORO_TOKEN?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
