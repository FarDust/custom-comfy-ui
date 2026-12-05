<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { fetchPage, GalleryFailure, type GalleryAsset } from './galleryApi'

const assets = ref<GalleryAsset[]>([])
const cursor = ref<string>()
const pending = ref(false)
const notice = ref('')
const needsSignIn = ref(false)
const initialized = ref(false)
const formatter = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' })
let currentRequest: AbortController | undefined

async function load(reset: boolean) {
  if (pending.value) return
  const nextCursor = reset ? undefined : cursor.value
  const request = new AbortController()
  currentRequest = request
  pending.value = true
  notice.value = ''
  needsSignIn.value = false
  if (reset) {
    assets.value = []
    cursor.value = undefined
    initialized.value = false
  }
  try {
    const page = await fetchPage(nextCursor, request.signal)
    if (request.signal.aborted) return
    const existing = reset ? [] : assets.value
    const seen = new Set(existing.map((asset) => asset.id))
    assets.value = [...existing, ...page.assets.filter((asset) => !seen.has(asset.id))]
    cursor.value = page.next_cursor
    initialized.value = true
  } catch (error) {
    if (request.signal.aborted) return
    const reason = error instanceof GalleryFailure ? error.reason : 'unavailable'
    needsSignIn.value = reason === 'sign-in'
    notice.value = {
      'sign-in': 'Refresh after signing in.',
      forbidden: 'Your account does not have access to saved outputs.',
      unavailable: 'Could not load saved outputs. Try refreshing.'
    }[reason]
    if (reason !== 'unavailable') {
      assets.value = []
      cursor.value = undefined
      initialized.value = false
    }
  } finally {
    if (!request.signal.aborted) pending.value = false
  }
}

onMounted(() => void load(true))
onUnmounted(() => currentRequest?.abort())
</script>

<template>
  <section
    aria-label="Saved outputs"
    :aria-busy="pending"
    class="cog:min-h-full cog:bg-gallery-panel cog:p-3 cog:text-gallery-text"
  >
    <header class="cog:mb-3 cog:flex cog:items-center cog:justify-between cog:gap-3">
      <h2 class="cog:my-0 cog:text-base cog:font-semibold">Saved outputs</h2>
      <button
        type="button"
        :disabled="pending"
        class="cog:cursor-pointer cog:rounded cog:border cog:border-gallery-border cog:px-2 cog:py-1 cog:text-sm cog:focus-visible:outline-2 cog:focus-visible:outline-gallery-focus cog:disabled:opacity-50"
        @click="load(true)"
      >Refresh</button>
    </header>
    <div v-if="notice" role="status" class="cog:text-sm cog:text-gallery-muted">
      <a
        v-if="needsSignIn"
        href="/api/output-gallery/session"
        target="_blank"
        rel="noopener"
        class="cog:text-gallery-text cog:underline cog:focus-visible:outline-2 cog:focus-visible:outline-gallery-focus"
      >Sign in</a>
      <p>{{ notice }}</p>
    </div>
    <p v-else-if="pending && !initialized" role="status" class="cog:text-sm cog:text-gallery-muted">Loading saved outputs…</p>
    <p v-else-if="initialized && !assets.length" role="status" class="cog:text-sm cog:text-gallery-muted">No saved outputs for this account.</p>
    <ul v-if="assets.length" class="cog:m-0 cog:grid cog:list-none cog:grid-cols-[repeat(auto-fit,minmax(7rem,1fr))] cog:gap-3 cog:p-0">
      <li v-for="asset in assets" :key="asset.id" class="cog:min-w-0">
        <a
          :href="asset.preview_url"
          target="_blank"
          rel="noopener"
          class="cog:block cog:overflow-hidden cog:rounded cog:border cog:border-gallery-border cog:text-gallery-text cog:no-underline cog:focus-visible:outline-2 cog:focus-visible:outline-gallery-focus"
        >
          <img
            v-if="asset.thumbnail_url"
            :src="asset.thumbnail_url"
            alt=""
            loading="lazy"
            decoding="async"
            class="cog:block cog:aspect-square cog:w-full cog:object-contain"
          />
          <span class="cog:block cog:px-2 cog:pt-2 cog:text-sm cog:break-all">{{ asset.name }}</span>
          <time
            :datetime="asset.created_at"
            class="cog:block cog:px-2 cog:pb-2 cog:text-xs cog:text-gallery-muted"
          >{{ formatter.format(new Date(asset.created_at)) }}</time>
        </a>
      </li>
    </ul>
    <button
      v-if="cursor"
      type="button"
      :disabled="pending"
      class="cog:mt-3 cog:cursor-pointer cog:rounded cog:border cog:border-gallery-border cog:px-3 cog:py-2 cog:text-sm cog:focus-visible:outline-2 cog:focus-visible:outline-gallery-focus cog:disabled:opacity-50"
      @click="load(false)"
    >{{ pending ? 'Loading…' : 'Load older outputs' }}</button>
  </section>
</template>
