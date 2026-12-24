import { defineConfig } from 'vitest/config';

export default defineConfig({
  build: { outDir: 'dist', target: 'es2022', sourcemap: false },
  // the stylesheet is read as text by test/narrow-column-css.test.ts; other CSS stays unprocessed
  test: { environment: 'node', include: ['test/**/*.test.ts'], css: { include: [/src\/style\.css/] } },
});
