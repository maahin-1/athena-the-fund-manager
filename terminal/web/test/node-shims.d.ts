// The web project does not carry @types/node. narrow-column-css.test.ts reads the stylesheet from disk, so it needs just these two calls typed.
declare module 'node:fs' {
  export function readFileSync(path: string, encoding: 'utf-8'): string;
}
declare module 'node:url' {
  export function fileURLToPath(url: URL | string): string;
}
