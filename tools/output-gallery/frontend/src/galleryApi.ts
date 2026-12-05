import { z } from 'zod'

const assetPath = '/api/output-gallery/assets'
const uuid = z.uuid()
const pageSchema = z
  .object({
    total: z.number().int().nonnegative(),
    has_more: z.boolean(),
    next_cursor: uuid.optional(),
    assets: z.array(z.object({
      id: uuid,
      name: z.string().min(1),
      created_at: z.iso.datetime(),
      preview_url: z.string(),
      thumbnail_url: z.string().nullable()
    }))
  })
  .refine((page) => page.has_more === (page.next_cursor !== undefined))
  .refine((page) => page.assets.every(
    (asset) => asset.preview_url === assetPath + '/' + asset.id + '/content' &&
      (asset.thumbnail_url === null ||
        asset.thumbnail_url === assetPath + '/' + asset.id + '/thumbnail')
  ))

export type GalleryPage = z.infer<typeof pageSchema>
export type GalleryAsset = GalleryPage['assets'][number]

export class GalleryFailure extends Error {
  constructor(readonly reason: 'sign-in' | 'forbidden' | 'unavailable') {
    super(reason)
  }
}

export async function fetchPage(
  after: string | undefined,
  signal: AbortSignal
): Promise<GalleryPage> {
  const query = new URLSearchParams({ limit: '16' })
  if (after) query.set('after', after)
  const response = await fetch(assetPath + '?' + query, {
    credentials: 'same-origin',
    redirect: 'manual',
    signal
  })
  if (response.type === 'opaqueredirect' || response.status === 401) {
    throw new GalleryFailure('sign-in')
  }
  if (response.status === 403) throw new GalleryFailure('forbidden')
  if (!response.ok) throw new GalleryFailure('unavailable')
  return pageSchema.parse(await response.json())
}
