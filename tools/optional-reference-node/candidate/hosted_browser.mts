import { chromium, expect } from '@playwright/test'
import type { ComfyApp } from './src/scripts/app'

type AppWindow = Window & { app?: ComfyApp }

const origin = 'http://127.0.0.1:7860'
const empty = 'No reference'
const nodeType = 'FarDustOptionalReferenceImage'
const browser = await chromium.launch()
try {
  const page = await browser.newPage({ serviceWorkers: 'block' })
  await page.route('**/*', (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort()
  )
  const graph = {
    version: 0.4,
    last_node_id: 2,
    last_link_id: 1,
    nodes: [
      {
        id: 1, type: nodeType, pos: [20, 20], size: [260, 100],
        flags: {}, order: 0, mode: 0, inputs: [], widgets_values: [empty],
        outputs: [
          { name: 'image', type: 'IMAGE', links: [] },
          { name: 'has_image', type: 'BOOLEAN', links: [1] }
        ]
      },
      {
        id: 2, type: 'PreviewAny', pos: [350, 20], size: [260, 100],
        flags: {}, order: 1, mode: 0, outputs: [],
        inputs: [{ name: 'source', type: '*', link: 1 }]
      }
    ],
    links: [[1, 1, 1, 2, 0, 'BOOLEAN']],
    groups: [],
    config: {},
    extra: { linearData: { inputs: [['1', 'image']], outputs: ['2'] } }
  }

  const field = page.getByTestId('app-mode-widget-item')
  const picker = field.getByTestId('drop-zone-indicator')
  const preview = field.getByTestId('drop-zone-media')
  const missingReferenceRequests: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname.endsWith('/view') && url.searchParams.get('filename') === empty)
      missingReferenceRequests.push(url.pathname)
  })

  async function openApp(saved: unknown) {
    await page.goto(origin)
    await page.waitForFunction(() => !!(window as AppWindow).app?.extensionManager)
    await page.evaluate(async (workflow) => {
      const app = (window as AppWindow).app
      if (!app) throw new Error('The packaged Comfy UI is unavailable')
      await app.loadGraphData(workflow as Parameters<ComfyApp['loadGraphData']>[0])
      if (!document.querySelector('[data-testid="linear-widgets"]'))
        await app.extensionManager.command.execute('Comfy.ToggleLinear')
    }, saved)
    await expect(picker).toBeVisible()
  }

  const readChoice = () => page.evaluate((type) => {
    const app = (window as AppWindow).app
    return app?.graph.nodes.find((node) => node.type === type)
      ?.widgets?.find((widget) => widget.name === 'image')?.value
  }, nodeType)

  await openApp(graph)
  await expect.poll(readChoice).toBe(empty)
  await expect(preview).toHaveCount(0)
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), picker.click()])
  const upload = page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith('/upload/image') && response.ok()
  )
  const fileName = 'app-mode-synthetic.png'
  const pixels = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC',
    'base64'
  )
  await chooser.setFiles({ name: fileName, mimeType: 'image/png', buffer: pixels })
  await upload
  await expect.poll(readChoice).toBe(fileName)
  await expect(preview).toBeVisible()
  await expect.poll(() => preview.evaluate((image: HTMLImageElement) => image.naturalWidth))
    .toBeGreaterThan(0)
  await field.getByRole('button', { name: 'Clear', exact: true }).click()
  await expect.poll(readChoice).toBe(empty)
  await expect(preview).toHaveCount(0)
  const saved = await page.evaluate(() => (window as AppWindow).app?.graph.serialize())
  if (!saved) throw new Error('The fixture could not be serialized after clearing')
  await openApp(saved)
  await expect.poll(readChoice).toBe(empty)
  await expect(preview).toHaveCount(0)
  const refreshed = await page.evaluate(async () => {
    const app = (window as AppWindow).app
    if (!app) throw new Error('The packaged Comfy UI is unavailable')
    return app.reloadNodeDefs()
  })
  expect(refreshed).toBe(true)
  await expect(picker).toBeVisible()
  expect(missingReferenceRequests).toEqual([])
  console.log('Packaged Chromium picker, upload, clear, reopen and refresh passed')
} finally {
  await browser.close()
}
