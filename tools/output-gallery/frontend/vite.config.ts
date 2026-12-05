import tailwind from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue(), tailwind()],
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
  build: {
    outDir: '../comfy_extension/web',
    emptyOutDir: true,
    lib: {
      entry: 'src/main.ts',
      formats: ['es'],
      fileName: 'scoped-output-gallery',
      cssFileName: 'scoped-output-gallery'
    },
    rollupOptions: {
      external: ['@comfy/extension-host'],
      output: {
        paths: { '@comfy/extension-host': '/scripts/app.js' }
      }
    }
  }
})
