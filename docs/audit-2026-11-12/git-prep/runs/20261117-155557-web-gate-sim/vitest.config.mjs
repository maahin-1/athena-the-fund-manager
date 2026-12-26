export default {
  root: 'C:/Users/USER/ath-wp07/cand-sim/terminal/web',
  envDir: 'C:/Users/USER/ath-wp07/web-work-1/no-dotfiles',
  cacheDir: 'C:/Users/USER/ath-wp07/web-work-1/vite-cache',
  server: { fs: { allow: ['C:/Users/USER/ath-wp07/cand-sim/terminal/web', 'C:/Users/USER/ath-wp07/web-work-1/guard'] } },
  test: { environment: 'node', include: ['test/**/*.test.ts'], setupFiles: ['C:/Users/USER/ath-wp07/web-work-1/guard/guard.setup.v3.mjs'] },
};
