import { app } from '@comfy/extension-host'
import { createApp, type App } from 'vue'

import GalleryPanel from './GalleryPanel.vue'
import './style.css'

const extensionId = 'Altair.OutputGallery'
const stylesheet = new URL(import.meta.url)
stylesheet.pathname = stylesheet.pathname.replace(/[^/]+$/, 'scoped-output-gallery.css')

app.registerExtension({
  name: extensionId,
  setup() {
    let mounted: App<Element> | undefined
    const style = document.createElement('link')
    style.rel = 'stylesheet'
    style.href = stylesheet.href
    document.head.append(style)

    function destroy() {
      mounted?.unmount()
      mounted = undefined
    }

    app.extensionManager.registerSidebarTab({
      id: 'altair-output-gallery',
      title: 'Saved outputs',
      tooltip: 'Saved outputs',
      icon: 'icon-[lucide--image]',
      type: 'custom',
      render(container) {
        destroy()
        mounted = createApp(GalleryPanel)
        mounted.mount(container)
      },
      destroy
    })
  }
})
