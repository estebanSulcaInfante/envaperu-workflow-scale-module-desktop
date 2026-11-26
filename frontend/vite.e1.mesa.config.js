import { defineConfig, mergeConfig } from 'vite';
import stationConfig from './vite.config.js';

export default mergeConfig(stationConfig, defineConfig({
  build: {
    outDir: '../build/e1-inventory-frontend',
    rollupOptions: { input: 'e1.html' },
  },
}));
