import { defineConfig, type Plugin } from 'vite'
import vue from '@vitejs/plugin-vue'
import path from 'node:path'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const projectRoot = fileURLToPath(new URL('.', import.meta.url))

// Precache only the entry, canvas route and their static dependencies. Draft data lives in IndexedDB.
function canvasOfflineShell(): Plugin {
  return {
    name: 'canvas-offline-shell',
    apply: 'build',
    enforce: 'post',
    generateBundle(_, bundle) {
      const assets = new Set(['/index.html', '/theme/workspace.css', '/console-mark.svg'])
      function collect(name: string) {
        const file = bundle[name]
        if (!file || file.type !== 'chunk' || assets.has('/' + name)) return
        assets.add('/' + name)
        for (const css of file.viteMetadata?.importedCss ?? []) assets.add('/' + css)
        file.imports.forEach(collect)
      }
      for (const file of Object.values(bundle)) {
        if (file.type === 'chunk' && (file.isEntry || ['FreeCanvasView', 'V2AppShell'].includes(file.name))) collect(file.fileName)
      }
      const urls = JSON.stringify([...assets].sort())
      const version = createHash('sha256').update(urls).digest('hex').slice(0, 16)
      const worker = readFileSync(path.join(projectRoot, 'canvasOfflineWorker.js'), 'utf8')
      const prelude = `const CACHE = "comfy-canvas-shell-${version}"
const URLS = ${urls}
`
      this.emitFile({ type: 'asset', fileName: 'canvas-offline.js', source: prelude + worker })
    },
  }
}

export default defineConfig({
  root: projectRoot,
  plugins: [vue(), canvasOfflineShell()],
  resolve: {
    alias: {
      '@': path.resolve(projectRoot, 'src'),
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('@vue-flow')) return 'vendor-vueflow'
          if (id.includes('naive-ui') || id.includes('vueuc') || id.includes('vooks') || id.includes('seemly')) {
            return 'vendor-naive'
          }
          if (id.includes('vue-router') || id.includes('pinia') || id.includes('@vue/') || id.includes('/vue/')) {
            return 'vendor-vue'
          }
        },
      },
    },
  },
  server: {
    host: '0.0.0.0',
    port: 4444,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8000', ws: true },
      '/s/': { target: 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
})
