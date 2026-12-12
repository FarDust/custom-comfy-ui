# Scoped ComfyUI output gallery API

The Saved outputs sidebar serves historical images from a ComfyUI output mount using a separate, persistent catalog. It accepts a Keycloak access token with the configured audience and client role. Each catalog query uses the authenticated token subject. The application exposes read-only list, thumbnail and original-content routes under `/api/output-gallery/assets` and a session sign-in landing under `/api/output-gallery/session`.

Use Python 3.13 and `uv run --project tools/output-gallery --locked`.

## Register historical output

Store the manifest as an operator-controlled local file separate from output writes. Record a verified Keycloak subject and the authoritative source for its ownership claims. The path is relative to the existing ComfyUI output root. Compute and verify one SHA-256 per file. Files without attributable ownership stay out of the manifest.

```json
{
  "subject": "keycloak-subject-from-verified-identity",
  "evidence": "approved import receipt reference",
  "files": [
    {
      "path": "historical/example.png",
      "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
    }
  ]
}
```

Set `COMFY_OUTPUT_GALLERY_OUTPUT_ROOT` to the existing image mount. Configure a separate, pre-provisioned, writable Linux catalog mount with the following settings.

- `COMFY_OUTPUT_GALLERY_CATALOG_MOUNT` is the absolute dedicated mount path inside ComfyUI.
- `COMFY_OUTPUT_GALLERY_CATALOG_MOUNT_ROOT` and `COMFY_OUTPUT_GALLERY_CATALOG_MOUNT_SOURCE` are the exact filesystem root and source from that mount's verified `/proc/self/mountinfo` entry.
- `COMFY_OUTPUT_GALLERY_CATALOG_FILESYSTEM` is `ext4`, `xfs` or `btrfs` as verified by the named storage owner.
- `COMFY_OUTPUT_GALLERY_DATABASE_PATH` is the absolute path of one regular database file directly inside that mount.

Initialize a deliberately new catalog with `uv run --project tools/output-gallery --locked comfy-output-gallery init-catalog` or recover an existing catalog with `restore-catalog <absolute-snapshot> --sha256 <verified-digest>`. Both require that the destination file be absent. For an existing legacy v0 catalog, stop the gallery, run `backup-catalog <absolute-fresh-scratch-file> --legacy`, retain the recorded hash, and verify an independent `restore-catalog <absolute-snapshot> --sha256 <verified-digest> --legacy` on a separate approved rollback mount. The legacy restore preserves version 0 and its owner records. It requires an absent target and retains any existing database or SQLite sidecar. Run `migrate-catalog` on the original only after verifying that recovery route. The current application still requires migration before it can serve restored version 0 data. Normal startup and import require the current version and never create a substitute database or update its schema. Run `uv run --project tools/output-gallery --locked comfy-output-gallery import-manifest <verified-manifest.json>`. Capture an online snapshot with `backup-catalog <absolute-fresh-scratch-file>`. Destination and restore source must be in a separate existing directory outside both mounts, and directly inside `COMFY_OUTPUT_GALLERY_CATALOG_TRANSFER_ROOT`. The catalog directory, DB, its SQLite sidecars, scratch directory and restore input must be owned by the effective caller and allow no group or other access. Establish these permissions through the storage operator before activation. Preserve the returned digest with the snapshot, transfer it through approved backup custody, and exercise restore on an independent POSIX volume. Backup and restore check SQLite integrity and publish no replacement over an existing catalog.

If SQLite reports that an interrupted write needs rollback, the configured live gallery and online backup can recover the existing catalog on its verified private mount. The catalog and journal must pass custody checks before SQLite opens the database for recovery. SQLite can remove the journal after successful rollback even if the recovered catalog fails the later schema check. Such a failure stops the operation. Restore input remains read-only and must be a standalone snapshot.

The import command accepts at most 500 files per atomic import. Re-importing the same subject, path and bytes preserves the existing identifier and fills a missing thumbnail. Re-run the verified manifest to add thumbnails for existing catalog rows that predate thumbnail storage. The gallery links these rows by filename while their thumbnails are absent.

## Build, mount and authenticate

The generic and CUDA images build and copy the sidebar from the locked frontend dependencies. The same image layer installs the gallery Python package using its runtime lock constraints alongside the existing ComfyUI requirements. The mount stays disabled by default. Existing image CI exercises the Python tests, the default-hidden startup and the opt-in native ComfyUI extension loader in an isolated CPU container.

For development outside the image build, build the typed Vue sidebar into the Comfy extension's web directory.

```powershell
npm --prefix tools/output-gallery/frontend ci
npm --prefix tools/output-gallery/frontend run build
```

Set `COMFY_OUTPUT_GALLERY_ISSUER`, `COMFY_OUTPUT_GALLERY_JWKS_URI`, `COMFY_OUTPUT_GALLERY_AUDIENCE` and `COMFY_OUTPUT_GALLERY_ROLE`. Read the JWKS URI from trusted Keycloak discovery and configure the gallery client audience and role through the cluster's existing identity workflow.

Install the Python package into the ComfyUI runtime, then register the [custom extension](comfy_extension/__init__.py) under the existing custom-node mount. Set `COMFY_OUTPUT_GALLERY_ENABLED=true` to register the owner-scoped routes during ComfyUI startup. Keep native Assets disabled. The composition root exposes `create_routes(ServerSettings())` for aiohttp integration. An isolated rehearsal can use `uv run --project tools/output-gallery --locked comfy-output-gallery serve` on loopback. Browser sessions use the existing oauth2-proxy forwardAuth on the `/api/output-gallery/` path prefix. Apply the established sign-in redirect on the session landing so a top-level browser request can finish login. Apply the same authentication to the list, thumbnail and original-image paths. Strip inbound `X-Auth-Request-Access-Token`, then forward the value from a successful oauth2-proxy auth response and enable `COMFY_OUTPUT_GALLERY_ALLOW_FORWARDED_ACCESS_TOKEN`. The app validates that token exactly like a bearer access token. Copy the access-token header from oauth2-proxy and omit its `Authorization` ID-token header. Keep access tokens out of proxy logs.

`GET /api/output-gallery/assets?limit=50` returns the current subject's page. Reuse `next_cursor` as the next page's `after`. The panel uses the returned `thumbnail_url` for its image cards and fetches the verified original from `preview_url` when the user opens it. Original support covers PNG, JPEG and WebP up to 32 MiB and 32 million pixels. Import stores one WebP derivative per asset, up to 320 pixels on the longest side and 128 KiB. Both responses require the same authorized subject.

## Verification

```powershell
uv run --project tools/output-gallery --locked pytest tools/output-gallery/tests -q
```

With the built sidebar and a verified Chromium debug endpoint listening on loopback port 9222, run `uv run --project tools/output-gallery --locked python tools/output-gallery/tests/browser_cdp.py`. It exercises the production bundle in temporary real browser contexts against a synthetic host extension manager and signed test subjects. The fixture uses 1024×1536 synthetic originals, verifies that the first page fetches only thumbnails, opens one original and reopens the panel. Live Keycloak, the production ComfyUI runtime, the production reverse proxy, and the trusted historical mapping require separate end-to-end verification before rollout. See the [gallery ADR](../../docs/adr/comfyui_scoped_output_gallery_adr.md).
