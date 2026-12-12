import { chromium, expect } from '@playwright/test'
import type { Locator } from '@playwright/test'
import type { ComfyApp } from './src/scripts/app'

type PickerEvent = {
  kind: 'pointerdown' | 'click' | 'native-file-click'
  key?: string
  detail?: number
  x?: number
  y?: number
  trusted?: boolean
  active: boolean
  connected: boolean
}
type AppWindow = Window & { app?: ComfyApp; hostedPickerEvents?: PickerEvent[] }

const origin = 'http://127.0.0.1:7860'
const empty = 'No reference'
const nodeType = 'FarDustOptionalReferenceImage'
const pixels = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC',
  'base64'
)
function actionabilityFailure(reason: unknown) {
  const message = reason instanceof Error ? reason.message : ''
  const conditions = [
    ['strictness', /strict mode violation|resolved to (?:[2-9]|\d{2,}) elements/i],
    ['detached', /(?:element|frame) (?:was|is) detached|not attached to the DOM/i],
    ['off-viewport', /outside (?:of )?the viewport|not in the viewport/i],
    ['intercepted-pointer', /intercepts? pointer events|another element would receive the click/i],
    ['unstable', /element is not stable/i],
    ['hidden', /element is not visible/i],
    ['disabled', /element is not enabled|element is disabled/i],
    ['frame-closed', /target page, context or browser has been closed|frame was detached/i],
    ['retrying', /retrying click action|retrying pointer action/i],
    ['scrolling', /scrolling into view/i],
    ['actionability-wait', /waiting for element to be visible, enabled and stable/i]
  ] as const
  const knownNames = ['TimeoutError', 'TargetClosedError', 'Error']
  const name = reason instanceof Error
    ? (knownNames.includes(reason.name) ? reason.name : 'OtherError')
    : 'UnknownRejection'
  return {
    name,
    conditions: conditions.filter(([, pattern]) => pattern.test(message)).map(([kind]) => kind)
  }
}

async function inspectHitTarget(button: Locator) {
  try {
    return await button.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      const style = getComputedStyle(element)
      const tolerance = (value: number) => Math.round(value * 100) / 100
      const viewport = { width: innerWidth, height: innerHeight }
      function describe(hit: Element) {
        const tag = hit.tagName.toLowerCase()
        const allowedTags = ['html', 'body', 'button', 'div', 'span', 'input', 'dialog', 'canvas', 'img', 'svg', 'path']
        const allowedTestIds = [
          'app-loading-overlay', 'app-mode-widget-item', 'drop-zone-indicator',
          'drop-zone-media', 'linear-widgets', 'coach-landing', 'coach-landing-overlay'
        ]
        const testId = hit.getAttribute('data-testid')
        const pointerEvents = getComputedStyle(hit).pointerEvents
        return {
          tag: allowedTags.includes(tag) ? tag : 'other',
          testId: testId && allowedTestIds.includes(testId) ? testId : undefined,
          insidePicker: element.contains(hit),
          inAppField: !!hit.closest('[data-testid="app-mode-widget-item"]'),
          inModal: !!hit.closest('dialog, [role="dialog"], [aria-modal="true"]'),
          pointerEvents: pointerEvents === 'none' ? 'none' : 'other'
        }
      }
      const visible = {
        left: Math.max(0, rect.left),
        top: Math.max(0, rect.top),
        right: Math.min(viewport.width, rect.right),
        bottom: Math.min(viewport.height, rect.bottom)
      }
      const points = [
        { kind: 'center', x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }
      ]
      if (visible.left < visible.right && visible.top < visible.bottom)
        points.push({
          kind: 'visible-center',
          x: (visible.left + visible.right) / 2,
          y: (visible.top + visible.bottom) / 2
        })
      return {
        viewport,
        rect: {
          x: tolerance(rect.x), y: tolerance(rect.y),
          width: tolerance(rect.width), height: tolerance(rect.height)
        },
        connected: element.isConnected,
        clientRects: element.getClientRects().length,
        pointerEvents: style.pointerEvents === 'none' ? 'none' : 'other',
        hiddenOverflowAncestor: (() => {
          for (let parent = element.parentElement; parent; parent = parent.parentElement) {
            const { overflowX, overflowY } = getComputedStyle(parent)
            if (overflowX === 'hidden' || overflowY === 'hidden' ||
                overflowX === 'clip' || overflowY === 'clip') return true
          }
          return false
        })(),
        hits: points.map(({ kind, x, y }) => ({
          kind, x: tolerance(x), y: tolerance(y),
          stack: document.elementsFromPoint(x, y).slice(0, 4).map(describe)
        }))
      }
    }, undefined, { timeout: 3_000 })
  } catch (error) {
    return { unavailable: actionabilityFailure(error) }
  }
}

const browser = await chromium.launch()
try {
  const page = await browser.newPage({ serviceWorkers: 'block', locale: 'en-US' })
  await page.addInitScript(() => {
    const appWindow = window as AppWindow
    const state: PickerEvent[] = []
    appWindow.hostedPickerEvents = state
    function record(event: PickerEvent) {
      if (state.length < 16) state.push(event)
    }
    for (const kind of ['pointerdown', 'click'] as const) {
      document.addEventListener(kind, (event) => {
        if (!(event.target instanceof Element)) return
        const button = event.target.closest('button[data-testid="drop-zone-indicator"]')
        const field = button?.closest('[data-testid="app-mode-widget-item"]')
        if (!field || !button) return
        record({
          kind,
          key: field.getAttribute('data-widget-key')?.split(':').slice(-2).join(':'),
          detail: event.detail,
          x: event.clientX,
          y: event.clientY,
          trusted: event.isTrusted,
          active: navigator.userActivation.isActive,
          connected: button.isConnected
        })
      }, true)
    }
    const nativeClick = HTMLInputElement.prototype.click
    HTMLInputElement.prototype.click = function () {
      if (this.type === 'file') {
        record({
          kind: 'native-file-click',
          active: navigator.userActivation.isActive,
          connected: this.isConnected
        })
      }
      return nativeClick.call(this)
    }
  })
  await page.route('**/*', (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort()
  )

  const pageFailures = { errorConsoleCount: 0, pageErrorCount: 0, fileChooserEvents: 0 }
  page.on('console', (message) => {
    if (message.type() === 'error') pageFailures.errorConsoleCount++
  })
  page.on('pageerror', () => { pageFailures.pageErrorCount++ })
  page.on('filechooser', () => { pageFailures.fileChooserEvents++ })
  const protocolChoosers: { mode: string; hasInput: boolean }[] = []
  const cdp = await page.context().newCDPSession(page)
  cdp.on('Page.fileChooserOpened', (event) => {
    if (protocolChoosers.length < 8)
      protocolChoosers.push({ mode: event.mode, hasInput: event.backendNodeId !== undefined })
  })
  await cdp.send('Page.enable')

  const graph = {
    version: 0.4,
    last_node_id: 4,
    last_link_id: 2,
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
      },
      {
        id: 3, type: 'LoadImage', pos: [20, 180], size: [260, 100],
        flags: {}, order: 2, mode: 0, inputs: [],
        outputs: [
          { name: 'IMAGE', type: 'IMAGE', links: [2] },
          { name: 'MASK', type: 'MASK', links: [] }
        ]
      },
      {
        id: 4, type: 'PreviewImage', pos: [350, 180], size: [260, 100],
        flags: {}, order: 3, mode: 0, outputs: [],
        inputs: [{ name: 'images', type: 'IMAGE', link: 2 }]
      }
    ],
    links: [[1, 1, 1, 2, 0, 'BOOLEAN'], [2, 3, 0, 4, 0, 'IMAGE']],
    groups: [],
    config: {},
    extra: { linearData: { inputs: [['3', 'image'], ['1', 'image']], outputs: ['2', '4'] } }
  }

  const fieldFor = (id: number) => page.getByTestId('app-mode-widget-item')
    .and(page.locator('[data-widget-key$=":' + id + ':image"]'))
  const stock = fieldFor(3)
  const field = fieldFor(1)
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
    const overlay = page.getByTestId('app-loading-overlay')
    await overlay.waitFor({ state: 'attached' })
    await overlay.waitFor({ state: 'hidden' })
    await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
    const browserViewport = await page.evaluate(() => ({
      width: innerWidth, height: innerHeight,
      documentWidth: document.documentElement.clientWidth,
      documentHeight: document.documentElement.clientHeight,
      visualWidth: window.visualViewport?.width,
      visualHeight: window.visualViewport?.height,
      devicePixelRatio
    }))
    console.log('App Mode ready viewport ' + JSON.stringify({
      configured: page.viewportSize(), observed: browserViewport
    }))
    await page.evaluate(async (workflow) => {
      const app = (window as AppWindow).app
      if (!app) throw new Error('The packaged Comfy UI is unavailable')
      const loaded = await app.loadGraphData(workflow as Parameters<ComfyApp['loadGraphData']>[0])
      if (loaded === false) throw new Error('The App Mode fixture graph failed to load')
      if (!document.querySelector('[data-testid="linear-widgets"]'))
        await app.extensionManager.command.execute('Comfy.ToggleLinear')
    }, saved)
    await expect(picker).toBeVisible()
  }

  const appModeLanding = page.getByTestId('coach-landing')
  const appModeSpotlight = page.getByTestId('coach-overlay')
  const otherDialogs = page
    .locator('dialog:modal, [role="dialog"], [aria-modal="true"], [data-reka-dialog-content][data-state="open"]')
    .and(page.locator(':not([data-testid="coach-landing"])'))
    .filter({ visible: true })

  async function requireNoUnrelatedDialog() {
    if (await otherDialogs.count() || await appModeSpotlight.isVisible())
      throw new Error('App Mode picker proof encountered an unexpected overlay')
  }

  async function settleAppModeGuide(allowClose = true) {
    const appModeArt = appModeLanding.locator('img[src="/assets/images/app-mode-landing.png"]')
    const overlay = page.getByTestId('coach-landing-overlay')
    const buttons = [stock.getByTestId('drop-zone-indicator'), picker]

    async function measureWorkspace() {
      const bodyBlocked = await page.evaluate(() => getComputedStyle(document.body).pointerEvents === 'none')
      const hits = await Promise.all(buttons.map(inspectHitTarget))
      return {
        bodyBlocked,
        pointerDisabled: hits.map((hit) => 'pointerEvents' in hit && hit.pointerEvents === 'none'),
        hitTargets: hits.map((hit) =>
          hit.hits?.some((point) => point.stack[0]?.insidePicker === true) ?? null
        )
      }
    }

    async function nextPaint() {
      await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
    }

    async function verifyInteractiveWorkspace() {
      await expect.poll(async () => {
        await requireNoUnrelatedDialog()
        if (await appModeLanding.isVisible() || await overlay.isVisible()) return false
        return (await measureWorkspace()).hitTargets.every((hit) => hit === true)
      }).toBe(true)
      await nextPaint()
      await requireNoUnrelatedDialog()
      await expect(appModeLanding).toBeHidden()
      await expect(overlay).toBeHidden()
      for (const button of buttons) await expect(button).toBeEnabled()
      const restored = await measureWorkspace()
      expect(restored.hitTargets).toEqual([true, true])
      return restored
    }

    await expect(page.getByTestId('linear-workflow-info')).toBeVisible()
    await expect(page.getByTestId('builder-widget-item')).toHaveCount(0)
    async function readState() {
      await requireNoUnrelatedDialog()
      if (await appModeLanding.isVisible())
        return await appModeArt.isVisible() ? 'app-mode-guide' : 'unexpected-overlay'
      if (await overlay.isVisible()) return 'pending'
      const current = await measureWorkspace()
      return current.hitTargets.every((hit) => hit === true) ? 'unobstructed' : 'pending'
    }
    await expect.poll(async () => {
      const state = await readState()
      if (state !== 'unobstructed') return state
      await nextPaint()
      return readState()
    }).not.toBe('pending')
    const state = await readState()
    if (state === 'unexpected-overlay')
      throw new Error('App Mode picker proof encountered an unexpected overlay')
    if (state === 'pending')
      throw new Error('App Mode workspace remained blocked without its recognized guide')
    if (state === 'unobstructed') {
      const ready = await verifyInteractiveWorkspace()
      console.log('App Mode guide evidence ' + JSON.stringify({ state, ...ready }))
      return state
    }

    if (!allowClose) throw new Error('The App Mode guide reopened after dismissal')
    await expect(overlay).toBeVisible()
    const close = appModeLanding.getByRole('button', { name: 'Close', exact: true })
    await expect(close).toBeVisible()
    await expect(close).toBeEnabled()
    await expect.poll(async () => (await measureWorkspace()).hitTargets).toEqual([false, false])
    console.log('App Mode guide evidence ' + JSON.stringify({ state, ...(await measureWorkspace()) }))
    await requireNoUnrelatedDialog()
    await close.click()
    await expect(appModeLanding).toBeHidden()
    await expect(overlay).toBeHidden()
    await requireNoUnrelatedDialog()
    const restored = await verifyInteractiveWorkspace()
    console.log('App Mode guide evidence ' + JSON.stringify({
      state: 'closed-with-user-click', ...restored
    }))
    return 'closed-with-user-click'
  }

  const readChoice = (id = 1) => page.evaluate((nodeId) => {
    const app = (window as AppWindow).app
    return app?.graph.nodes.find((node) => Number(node.id) === nodeId)
      ?.widgets?.find((widget) => widget.name === 'image')?.value
  }, id)

  async function selectFile(id: number, kind: 'stock' | 'optional') {
    const target = fieldFor(id)
    const button = target.getByTestId('drop-zone-indicator')
    await page.evaluate(() => { (window as AppWindow).hostedPickerEvents!.length = 0 })
    const before = { ...pageFailures }
    const protocolStart = protocolChoosers.length
    let stage = 'semantic-control'
    let control: { tag: string; disabled: boolean; hasAccessibleLabel: boolean } | undefined
    let click: PromiseSettledResult<void>['status'] | undefined
    let chooser: 'fulfilled' | 'rejected' | undefined
    let clickFailure: ReturnType<typeof actionabilityFailure> | undefined
    let chooserFailure: ReturnType<typeof actionabilityFailure> | undefined
    let beforeClick: Awaited<ReturnType<typeof inspectHitTarget>> | undefined
    let afterClick: Awaited<ReturnType<typeof inspectHitTarget>> | undefined
    let passed = false
    let failureType: string | undefined
    try {
      await expect(button).toBeVisible()
      await expect(button).toBeEnabled()
      control = await button.evaluate((element) => ({
        tag: element.tagName,
        disabled: element instanceof HTMLButtonElement && element.disabled,
        hasAccessibleLabel: !!element.getAttribute('aria-label')
      }))
      expect(control.tag).toBe('BUTTON')
      expect(control.disabled).toBe(false)
      stage = 'click-and-filechooser'
      beforeClick = await inspectHitTarget(button)
      await requireNoUnrelatedDialog()
      const [choose, clicked] = await Promise.allSettled([
        page.waitForEvent('filechooser'),
        button.click()
      ])
      click = clicked.status
      chooser = choose.status
      if (clicked.status === 'rejected') clickFailure = actionabilityFailure(clicked.reason)
      if (choose.status === 'rejected') chooserFailure = actionabilityFailure(choose.reason)
      if (clicked.status !== 'fulfilled' || choose.status !== 'fulfilled') {
        afterClick = await inspectHitTarget(button)
        return false
      }
      stage = 'upload-and-preview'
      const file = 'app-mode-' + kind + '.png'
      await Promise.all([
        page.waitForResponse((response) =>
          new URL(response.url()).pathname.endsWith('/upload/image') && response.ok()
        ),
        choose.value.setFiles({ name: file, mimeType: 'image/png', buffer: pixels })
      ])
      await expect.poll(() => readChoice(id)).toBe(file)
      const image = target.getByTestId('drop-zone-media')
      await expect(image).toBeVisible()
      await expect.poll(() => image.evaluate((element: HTMLImageElement) => element.naturalWidth))
        .toBeGreaterThan(0)
      passed = true
      return true
    } catch (error) {
      failureType = error instanceof Error && error.name === 'TimeoutError'
        ? 'timeout'
        : 'assertion-or-runtime'
      return false
    } finally {
      const browserState = await page.evaluate((nodeId) => {
        const app = (window as AppWindow).app
        const node = app?.graph.nodes.find((candidate) => Number(candidate.id) === nodeId)
        return {
          expectedNodeType: node?.type === (nodeId === 3 ? 'LoadImage' : 'FarDustOptionalReferenceImage'),
          imageWidgetPresent: node?.widgets?.some((widget) => widget.name === 'image') ?? false,
          uploadCallbackPresent: node?.widgets?.some(
            (widget) => widget.name === 'upload' && typeof widget.callback === 'function'
          ) ?? false,
          events: (window as AppWindow).hostedPickerEvents ?? []
        }
      }, id)
      console.log('App Mode picker evidence ' + JSON.stringify({
        kind, stage, passed, failureType, control, click, chooser, clickFailure,
        chooserFailure, beforeClick, afterClick, browserState,
        errorConsoleCount: pageFailures.errorConsoleCount - before.errorConsoleCount,
        pageErrorCount: pageFailures.pageErrorCount - before.pageErrorCount,
        fileChooserEvents: pageFailures.fileChooserEvents - before.fileChooserEvents,
        protocolChoosers: protocolChoosers.slice(protocolStart)
      }))
    }
  }

  await openApp(graph)
  await settleAppModeGuide()
  await expect.poll(readChoice).toBe(empty)
  await expect(preview).toHaveCount(0)
  const baseWorked = await selectFile(3, 'stock')
  const referenceWorked = await selectFile(1, 'optional')
  expect({ baseWorked, referenceWorked }).toEqual({ baseWorked: true, referenceWorked: true })

  await requireNoUnrelatedDialog()
  await field.getByRole('button', { name: 'Clear', exact: true }).click()
  await expect.poll(readChoice).toBe(empty)
  await expect(preview).toHaveCount(0)
  const saved = await page.evaluate(() => (window as AppWindow).app?.graph.serialize())
  if (!saved) throw new Error('The fixture could not be serialized after clearing')
  await openApp(saved)
  expect(await settleAppModeGuide(false)).toBe('unobstructed')
  await expect(stock.getByTestId('drop-zone-media')).toBeVisible()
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
  expect(pageFailures.pageErrorCount).toBe(0)
  console.log('Packaged Chromium stock and optional picker, upload, clear, reopen and refresh passed')
} finally {
  await browser.close()
}
