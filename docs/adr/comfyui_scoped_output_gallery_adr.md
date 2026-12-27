# Owner-scoped ComfyUI output gallery

## Context

ComfyUI 0.47.0 keeps job history in process memory. Mounted output files survive a restart and can still be read by known paths. ComfyUI Frontend 1.62.0's Assets sidebar uses the native persisted asset catalog when enabled and the completed-jobs list as its legacy source. The queue result view remains job-oriented. Public Comfy Mobile Link routes implement pairing, workflow conversion and push registration. Android's gallery listing transport has no verified contract with the new output API.

The native catalog survives restarts with stable IDs and exact file bytes. On ComfyUI 0.47.0 an isolated multi-user experiment returned the same indexed file to two profile selectors and a request without a selector. ComfyUI output paths and ordinary image metadata carry no authenticated owner. The native catalog starts with shared models, inputs and outputs. The existing mount provisions a global output directory and uses a FUSE-backed volume for the user directory.

## Decision

Keep native Assets disabled on the shared service. Add an owner-scoped read API and a Saved outputs sidebar registered through Comfy's native extension API. The sidebar uses Vue components, strict TypeScript and prefixed Tailwind utilities without the preflight reset to inherit the host theme. Keep its path independent of the native Jobs and Assets APIs. The existing proxy integration and Keycloak realm provide browser sessions, with route-specific forwardAuth. The resource server verifies the signed short-lived access token, authenticates its subject, and requires the gallery client audience and client role. The database keys authorization by subject for page queries, cursor lookups, stored thumbnails and individual original-image requests.

Historical membership comes from an operator-attested manifest tied to the verified subject. Record one relative path and SHA-256 per approved file. Verify that the file is within the output mount, is a supported image and has the exact recorded bytes. An unknown file remains on disk outside the index. Import transactions are additive, idempotent and reject reassignment. A future provenance workflow needs two bound events. Associate the verified subject with a server-attested submission ID and register only its completed writes in a server-owned output namespace. Core's current prompt endpoint accepts client identifiers and extra data, and output nodes use a shared output directory with a caller-selected filename prefix. Queue completion and node output references alone cannot establish ownership of a file in that directory. Keep registration based on the attested manifest until both events can be established. Current browser and mobile pairing flows can keep working independently of this API.

Use Python's SQLite for the catalog, with an indexed owner and stable keyset pagination. Put the database on a persistent POSIX mount. Keep the application independent of PromptQueue and filesystem listing on the request path. Limits apply to page sizes, import file counts, decoded image size and response sizes. During import, Pillow renders a 320-pixel bounded WebP thumbnail from the same SHA-256-verified bytes as the registered output. Store derivatives in an additive catalog table so earlier asset IDs remain stable. List queries read thumbnail availability without transferring thumbnail blobs. The panel fetches derivatives and requests the original on open. Missing or replaced originals return 404, and an existing derivative remains the previously verified owner's snapshot.

### Activation and catalog recovery

An enabled gallery checks the exact mount path, filesystem root and source against
Linux mount information before opening SQLite. The dedicated mount and its
filesystem must both be writable. The database is an existing regular file
directly under the catalog mount, outside the image mount. SQLite URI mode
`rw` and a full SQLite schema fingerprint and version check prevent activation against a missing, blank or incompatible file. Every connection verifies the original mount instance and regular-file identity before and after opening. A separate mount over the catalog basename or its SQLite sidecars also fails preflight. The effective service user must own the directory and files, with no group or other access. The checks allow same-authority regular SQLite WAL or journal files during normal operation and reject foreign files. Read methods open read-only connections. Schema changes are restricted to explicit initialization, supported legacy migration while stopped, or restore.

Initialization and restore are explicit CLI operations. SQLite's online backup
API creates a new snapshot in a separately owned directory. Restore stages the
input from a held private regular-file descriptor while retaining the approved scratch directory identity. It verifies the staged copy's approved SHA-256 and checks SQLite integrity and foreign keys before publishing it. Initialization, backup and restore reject pre-existing SQLite sidecars at their destinations. Publication fsyncs the verified staged file and links that held inode through Linux procfs `linkat` to refuse both a swapped source pathname and destination replacement. The Linux publisher fsyncs the directory after it links the new name.
The backup and digest are staging evidence. Independent custody, restore and
placement remain operational gates. The same pathname on a replacement worker does not establish that it has the approved mount or data.

Normal reads first open the catalog read-only. If SQLite reports `SQLITE_READONLY_ROLLBACK`, the live gallery and online backup may let SQLite recover the existing database through a non-creating writable connection. They recheck the configured mount, database identity and private regular rollback journal first. On success they validate the recovered schema and reopen read-only. SQLite can remove the journal after successful rollback, including when the subsequent application schema check fails. A custody failure stops before writable recovery. A supplied restore snapshot stays read-only and any adjacent journal blocks restore.

Before in-place migration, `backup-catalog --legacy` and `restore-catalog --legacy` provide a version-preserving rollback pair for the recognized v0 schemas. Both verify the full schema, SQLite integrity and foreign keys. Rehearsal restores to a fresh independently approved catalog. The expected backing on the current worker is a separately approved ext4 volume. This boundary covers different unprivileged local users and accidental storage drift. Coordinated maintenance must stop the gallery before a privileged operator changes the mount or DB identity. Version 0 does not pass normal activation checks. An operator can preserve that rollback artifact without making it current.

Startup creation was rejected because a misplaced or recreated volume could
appear to be a healthy empty gallery. Filesystem copies of a live SQLite
database were rejected because concurrent transactions can make them
inconsistent. Gallery-specific Keycloak authorization is a separate gate.

## Alternatives

- Enable native Assets. Native seeding and its SQLite query layer are operationally simpler. Their global ownership model would enumerate data across ComfyUI profiles and expose the native asset mutation routes.
- Run an owner-specific ComfyUI instance with an independently mounted output root. This would require moving or projecting attributable historical files and consume a separate runtime. It also would not provide ownership evidence for inherited global files.
- Infer ownership from a profile selector, timestamps, filename or embedded workflow. Those values are insufficient to establish ownership.
- Preserve or synthesize historical jobs. This conflates the output inventory with execution state and still leaves the owner unknown.
- Patch the ComfyUI Frontend build or replace its Generated view. The published sidebar registration API lets this view coexist with Comfy's normal job results. A packaged Vue extension avoids tying deployment to an exact built frontend module graph.
- Use a database and JWT implementation from scratch. SQLite owns transactional persistence and indexes. PyJWT owns RSA validation and JWKS caching. The existing ComfyUI stack already uses aiohttp, Pydantic and Pillow. PyJWT is MIT-licensed and maintained by the jpadilla/pyjwt project, with 5,733 GitHub stars against the 1,000 threshold at evaluation. Authlib (also established) provides a broader OAuth stack. A resource server that relies on the existing SSO flow needs JWT verification only.

Frontend tooling meets the 1,000-star adoption bar. At evaluation, Vue core had 55,283 stars, Zod 44,628, Tailwind CSS 99,146, Vite 84,428, Vue Language Tools 6,763 and TypeScript 111,998. The Vue team maintains Vue and its language tools. Tailwind Labs maintains Tailwind CSS. The Vite project maintains Vite and the Vue plugin. Colin McDonnell maintains Zod. Microsoft maintains TypeScript. TypeScript is Apache-2.0 and the other listed projects use MIT.

## Consequences and rollout

The API can return imported historical outputs without restoring their old prompt, queue or gallery grouping state. Integrate the browser consumer with an explicit feature flag. Keep the existing route accessible in its current scope and configure the gallery route only. Route integration needs valid browser session and image requests, a known entitled subject with a bounded attributable import, a different entitled subject, and denied unauthenticated and wrong-audience controls. Keycloak client audience and role mapping must pass with a real access token. Test exact historical originals, their dimensions and pagination after a restart. Roll back by disabling the gallery consumer and removing its route, retaining the separate catalog and original files.

## Packaging and CI

Both existing Dockerfiles use identical gallery stages. The official Node.js 24.23.0 Bookworm Slim builder is pinned to OCI digest `sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f`. A scratch stage passes the built JS and CSS to the final image. The final image resolves the gallery package using its locked dependency constraints in the same transaction as the stock runtime. The feature defaults to false and an opted-in extension requires both frontend files before adding any route.

The existing contract jobs run the gallery tests. The existing image jobs keep the default-dark CPU smoke and start a second, model-free process with only the gallery custom node enabled on an isolated network. That smoke verifies stock discovery, byte equality for both frontend files and the anonymous 401. CI adds no new jobs. For budget planning, allow up to two additional Linux runner minutes per image variant and one per existing test job. GitHub's standard Linux x64 reference rate is USD 0.006 per minute, with standard hosted runner usage free for this public repository. The image maintainers verify the incremental time on the first hosted runs.

### Pillow 13

Accept Pillow `>=12,<14` and lock 13.0.0. The [13.0.0 release notes](https://pillow.readthedocs.io/en/stable/releasenotes/13.0.0.html) remove no API that the gallery uses, so the import code stays unchanged. The `reducing_gap` step of `thumbnail()` now also applies to images with an alpha channel. New thumbnails of those images differ slightly from thumbnails stored with Pillow 12. Stored thumbnails stay valid and need no migration. [Thumbnail tests](../../tools/output-gallery/tests/test_thumbnails.py) cover this path, transparency and EXIF orientation.

The [stock carrier check](../../.github/actions/app-mode-carrier/action.yml) requires `tools/output-gallery` to match the signed stock release. This change differs from v1.8.0, so the check fails for both image variants until a new stock carrier with Pillow 13 is qualified, signed and pinned, as the [packaging ADR](comfyui_optional_reference_packaging_adr.md) requires. The check runs in the pull-request image jobs and in the [reusable build](../../.github/workflows/reusable-build.yml), so branch publishing and signed-tag releases stop too. Pin the new carrier before or together with this change. Images built from the v1.8.0 carrier keep Pillow 12.

The gallery lock also constrains the single dependency install of both Dockerfiles. A new stock image therefore moves the whole ComfyUI runtime to Pillow 13: ComfyUI core and its image nodes, torchvision, diffusers, scikit-image, imageio and mounted custom nodes. The gallery tests do not cover those users. The carrier qualification must check at least these changes from the release notes:

- Saving a 32-bit `I` mode image as PNG raises `OSError`. Pillow 12 clipped the values to 16 bits. Convert to `I;16` first.
- `resize()` applies `reducing_gap` to RGBA and LA images.
- `ImageOps.pad()` and `ImageOps.expand()` keep the source `transparency` value.
- Filters and conversions of 16-bit images keep the full value range.

## Verification

The API tests pass on Python 3.12 and 3.13 with actual aiohttp requests and RSA-signed tokens. They cover independent CLI import and database reopen, pagination, empty access for unowned files, rejected foreign assets and cursors, a spoofed profile selector, wrong token audience and signer, a missing role, content digest mismatch and import transaction rollback. A real Brave browser loads the compiled sidebar bundle through the standalone host fixture with synthetic authenticated accounts. The staging smoke verified 16 of 17 Alice images on the first page, the additional image after pagination, exactly one Bob image, and the anonymous sign-in link. All fixtures used 1024×1536 originals. Alice's thumbnail traffic totaled 285,136 bytes with zero original transfers before opening an image, then exactly one 1,287,329-byte original. Reopening the sidebar restored its first page. The three temporary browser contexts were disposed. The production identity and route integration and Android protocol require separate validation.

- [Candidate API and import tool](../../tools/output-gallery/README.md)
- [Pinned Core Assets contract](https://github.com/Comfy-Org/ComfyUI/blob/4ff9e8438fef74e5953a852e9ce22b738f0c837a/app/assets/docs/README.md)
- [Pinned frontend Assets store](https://github.com/Comfy-Org/ComfyUI_frontend/blob/c19e238559539c11cf8c643a2bd8cdc403262517/src/platform/assets/stores/assetsStore.ts)
- [Pinned Mobile Link HTTP routes](https://github.com/saurabhthesuperhero/comfymobile-link/blob/cdde1797e3023fb5fcd4eaac628744cf2344117d/comfymobile_link/routes.py)
