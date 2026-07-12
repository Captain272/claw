import { defineConfig, externalizeDepsPlugin } from 'electron-vite'
import tailwindcss from '@tailwindcss/vite'
import { resolve } from 'path'

export default defineConfig({
  main: {
    plugins: [externalizeDepsPlugin()],
    build: {
      outDir: 'dist/electron',
      lib: {
        entry: resolve(__dirname, 'electron/main.ts')
      }
    }
  },
  preload: {
    plugins: [externalizeDepsPlugin()],
    build: {
      outDir: 'dist/preload',
      lib: {
        entry: resolve(__dirname, 'electron/preload.ts')
      }
    }
  },
  renderer: {
    root: resolve(__dirname, 'renderer'),
    build: {
      outDir: resolve(__dirname, 'dist/renderer'),
      rollupOptions: {
        // index.html hosts the main app + the hash-routed windows (widget, buddy,
        // overlay, permission-helper). The notch island gets its OWN entry — it's a
        // bare always-on-top status canvas and shouldn't drag the app router along.
        // Emits dist/renderer/notch/index.html (electron/notch.ts loads that path;
        // in dev it's ${ELECTRON_RENDERER_URL}/notch/index.html).
        input: {
          index: resolve(__dirname, 'renderer/index.html'),
          notch: resolve(__dirname, 'renderer/notch/index.html')
        }
      }
    },
    plugins: [tailwindcss()]
  }
})
