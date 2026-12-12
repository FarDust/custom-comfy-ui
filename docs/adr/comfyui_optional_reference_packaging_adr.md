# ADR: Package the optional-reference App Mode candidate

## Context

An optional reference needs the native Python node and a frontend that recognizes
the declared empty choice. ComfyUI 0.48.0 pins stock `comfyui-frontend-package`
1.61.13. Both custom images verify that distribution during build. The unmodified
frontend 1.61.13 and 1.62.1 limit the visible App Mode picker to the stock media
node map. The newer tag is `939939459edbd81da5770c8b9a7804d7aa02ed8d`; the reviewed
frontend remains based on the Core-paired 1.61.13 pin.

## Decision

Build the reviewed frontend with upstream's frozen pnpm workspace and consume
its site using Core's `--front-end-root` override. The candidate overlay consumes
one signed-release carrier by immutable image digest and adds the verified site,
the optional-reference extension and the protected-mask extension. Core and its
official wheel stay installed as in the carrier. The carrier supports the
same Core source, PyTorch, Manager, model paths and mounted addon layout.

The [candidate Dockerfile](../../tools/optional-reference-node/candidate/Dockerfile)
lives outside the default `images` discovery. Its assembly context contains
only the packaged frontend and the two extension modules. The saved r4
workflow is kept in private qualification custody because its
application inputs are not part of the image. The published example in
`workflows/` serves its separate existing purpose.

The registry points to the carrier from a verified, signed release record.
`v1.7.0` is the first carrier line with Core `96489a738aa2b10cf8505d63348543d5d9e0595a`.
Its standard and CUDA runtime image digests are independent inputs. Each
candidate stays as a local image ID in the deliberately named test run.
The candidate Dockerfile and tests require neither PyPI or npm publication
nor a separate repository or image registry.

[Core CLI](https://github.com/Comfy-Org/ComfyUI/blob/96489a738aa2b10cf8505d63348543d5d9e0595a/comfy/cli_args.py),
[Core frontend manager](https://github.com/Comfy-Org/ComfyUI/blob/96489a738aa2b10cf8505d63348543d5d9e0595a/app/frontend_management.py),
[latest checked stock frontend](https://github.com/Comfy-Org/ComfyUI_frontend/blob/939939459edbd81da5770c8b9a7804d7aa02ed8d/src/components/builder/useLoaderDropIndicator.ts).

## Reproducible input and assembly

1. In a disposable Linux workspace, verify upstream frontend commit
   `bbd4f88a9dd8e0f91d7b027d3f44b578b170e560` and apply the reviewed frontend
   patch after checking SHA-256
   `fa44b111498e9136f3ae46f035d9f3ab34cfdf3d71ae1e511598218074591d14`.
   Require Git tree `87f441fac51ef8520e7231b0701d43713f6a083e` and unchanged
   `pnpm-lock.yaml` blob `271e6a8d73fc6cbb4ff1dda99b3e12d073aa358a`.
2. Pin the Linux x64 Node 26.8.2 release archive to SHA-256
   `40e1d3225c1c9ae9a2671c98ecb9857e4d5555026394f348645676798840d5c5`.
   Use pnpm 12.23.0, whose registry tarball SRI is
   `sha512-AtqU/68TP0YHQyKv5VL5DUC19xriWa77zNrMUIWx1hfpjWXgEx9XSLm2dEWXjuUFXX1ZpHPx7vDVBIVP781ZdQ==`.
   Pin the matching [Linux x64 glibc executable package](https://registry.npmjs.org/%40pnpm%2Fexe.linux-x64/12.23.0)
   to `sha512-vu/N1nUJxLA0IIumbxL/rR6leGA+++SQY0XL+5KPJ1O2kyvzJoLQYL1ibLGO7TRqsZ90wclboEdhIIWvr3Qsig==`.
   Verify the archives before extraction. Place the native executable in the
   installed package location that the wrapper resolves and invoke the wrapper
   with the pinned Node interpreter. This keeps pnpm's own binary bootstrap
   out of the offline build. Use the upstream `pnpm fetch` followed by
   `pnpm install --offline --frozen-lockfile` with the prepared store.
   Run the build without build credentials and with outbound traffic disabled
   once the declared dependencies have been fetched. Preserve any install
   failure for diagnosis instead of relaxing the lockfile.
3. Run upstream's `pnpm build` with `DISTRIBUTION=localhost`,
   `USE_PROD_CONFIG=true` and `ENABLE_MINIFY=true`. Record exact environment,
   tool versions, source tree, lock blob and patch digest. Record the upstream
   commit in `FRONTEND_COMMIT_HASH`; use the tree and artifact digests to
   distinguish this candidate from upstream's own 1.61.13 build. Keep the
   upstream GPL notice, changed-source notice and exact build instructions
   with the patched frontend source. Keep telemetry and upload credentials
   out of the build. For reproducibility acceptance, compare the canonical
   `dist` digest from two equivalent builds and inspect any differences.
4. Prepare the minimal packet below. Set `provenance.json` to identify the
   upstream repository, revision, patch SHA-256, patched Git tree, lockfile
   blob, toolchain pins and observed build command. `COPYING` is the exact
   upstream frontend license (SHA-256
   `3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986`).
   `SHA256SUMS` is generated from the `frontend` directory
   using the same relative paths and bytewise sort as the image validation.
   Hold its digest in the separate producer receipt.

```text
assembly/
  frontend/
    COPYING
    provenance.json
    SHA256SUMS
    site/                  # exact upstream Vite dist output
  nodes/
    optional_reference.py  # verified extension from tools/optional-reference-node
    protected_mask.py      # verified extension from tools/protected-mask-node
```

```bash
(cd "$assembly/frontend" &&
  find . -type f ! -path './SHA256SUMS' -print0 |
    LC_ALL=C sort -z | xargs -0 sha256sum > SHA256SUMS)

docker buildx build --load --network=none \
  --build-arg "COMFYUI_CARRIER=$verified_carrier_digest_reference" \
  --build-arg "FRONTEND_MANIFEST_SHA256=$verified_frontend_manifest_sha256" \
  -t local-only/comfy-app-mode-r4:87f441fa \
  -f tools/optional-reference-node/candidate/Dockerfile "$assembly"
```

Use the existing registry identity if the verified carrier is absent from the
admitted builder. The candidate build reads that immutable carrier and uses
only the local assembly packet. No registry write or release step is required.

[Node v26.8.2 checksums](https://nodejs.org/dist/v26.8.2/SHASUMS256.txt),
[pnpm 12.23.0 registry metadata](https://registry.npmjs.org/pnpm/12.23.0),
[upstream packaging recipe](https://github.com/Comfy-Org/ComfyUI_frontend/blob/bbd4f88a9dd8e0f91d7b027d3f44b578b170e560/.github/workflows/release-pypi-dev.yaml).

## Verification and release boundary

The [Comfy App Mode r4 candidate workflow](../../.github/workflows/app-mode-r4-candidate.yml)
runs on a public standard Ubuntu runner for same-repository pull requests
targeting `main` when a qualification input changes. It tests the exact PR
head. The ordinary pull request event makes this check available before the
workflow reaches the default branch. Once it is on the default branch,
maintainers can also dispatch it on a chosen ref. The workflow cancels older
runs for the same PR or manual ref. A skipped job is not qualification
evidence. Its 25-minute cap has a comparable gross cost of USD 0.30 before
the public standard-runner allowance. It grants read-only checkout access,
uses the anonymous public carrier digest and preserves only CI logs and
summary. It takes no private workflow or data as input.

The workflow verifies the pinned carrier tag with the pinned public signing
key and checks the published release identity and image digest through the
repository's contents-read Actions token. That token is limited to the release
lookup step and sent only to its fixed GitHub API URL. The exact upstream
frontend commit and tree are checked with Git and the pinned
[GitHub web-flow verification key](https://github.com/web-flow.gpg).
The workflow also verifies the frontend patch and lockfile. The exact
frontend delta is supplied under its upstream GPL terms next to `COPYING`.
Before preparing the build, the job confirms its checked-out Git HEAD
matches the PR head or the dispatched commit. The initial log records that
commit, the workflow source commit and the PR number when applicable. The
successful job summary pairs those identifiers with the frontend manifest.
The builder compiles in an isolated network namespace after fetching the
locked dependencies. The candidate image stays local with no published ports.
The witness runs Chromium under the standard runner user in the candidate's
network namespace, using the otherwise genuine runtime and a synthetic input.
The workflow opens the Docker-owned namespace by its sandbox identity first,
then compares the pinned file descriptor with the network namespace reported
by the exact fixture generation before entering it. The launcher closes that
descriptor before running Chromium as the standard runner user.
This path does not require the upstream DevTools extension. The existing
upstream browser regression with its fixture-supplied metadata remains part
of the frontend patch and a distinct test.

The hosted gate checks served assets, both real node registrations and the
protected-mask and reference CPU queue cases. Manager enumerates the carrier's
external custom-node search root at startup. The hosted fixture creates only an
empty config/comfy/custom_nodes tree under a fresh runner-owned directory,
binds it at /data read-only, and verifies the bind before starting. Both
qualification nodes load from the candidate image, and temporary images,
workflows and Manager user state use the existing writable tmpfs mounts.
The workflow verifies service readiness on the isolated loopback with a bounded
probe targeted by Docker container ID. For a failed CPU phase, the job records the command exit,
available PID and cgroup
memory samples, and the owned container's terminal state and recent events
before cleanup. The 4 GiB RAM, no additional swap and 256 PID limits match
the stock protected-mask witness. Both native queue witnesses keep their
existing time limits. The Chromium witness checks the
genuine stock and optional App Mode pickers with separate trusted clicks,
file uploads and previews, optional clear, workflow serialization and reopen,
and normal definition refresh. The hosted witness waits for the upstream
loading overlay to clear before loading its graph. It records and rechecks
the two upstream returning-user onboarding settings through Core's loopback
API in the disposable carrier. It rejects visible dialogs and requires both
enabled pickers to receive pointer hits. Its bounded diagnostics record
control and event states without capturing files or page contents.
First-use onboarding dismissal is outside this returning-user witness.
The full private r4, which carries
editing prompts and model references, needs its own authorized qualification.

[Workflow event semantics](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows),
[standard runner pricing](https://docs.github.com/en/billing/reference/actions-runner-pricing).

- Use a non-publishing qualification named `Comfy App Mode r4 candidate` in
  an admitted disposable Linux workspace. Keep the existing PR image builders
  and release jobs on their current paths. Workspace install, bundled build
  and Chromium timing are unmeasured. Record the first scoped PR run before
  extending this check to other paths or adding another trigger. Use synthetic
  files and independent input and output directories. Start one candidate by
  local image ID and exercise its packaged node copies on its isolated loopback.
- Run frontend Vitest for `useLoaderDropIndicator` and `missingMediaScan`,
  type checking and the `uploads and clears an optional custom image from app
  mode` Playwright scenario from the exact patched source. That browser test
  uses synthetic node metadata. Separately start the packaged Core with the
  two genuine native classes and verify `/object_info`, including the empty
  value, stock `image_upload` and the protected-mask schema. Serve the built
  site from the image. Compare fetched entry point and assets with the
  frontend manifest and read the image labels. Core reports the installed
  wheel in package inventory, and does not identify this custom root as a
  bundled frontend version. That inventory alone is insufficient evidence.
- Verify stock picker behavior, the required base image, two prompts, and the
  optional picker with absence, upload, clear, reopen, and live definition
  refresh. Record the outgoing prompt and the real registered node schema.
  Use a synthetic model-free queue for absent, selected and malformed files
  with the protected-mask checks. Verify the affected output fails on an
  invalid filename, and distinguish independent roots. A model-bearing r4
  render is a separate acceptance gate, not part of CPU packaging QA.

The frontend is GPL-3.0-only. The custom-comfy-ui project is MIT. Preserve
the frontend's own terms and upstream notices. Before any distribution of
the modified site or image, make the exact corresponding source, patch,
build instructions and license available to its recipients under the
applicable GPL terms. The candidate is not an official Comfy release. An
upstream submission may follow its own contributor agreement; that is a
separate maintainer action. [GPL version 3](https://opensource.org/license/gpl-3.0).

## Wheel alternative

Upstream builds a frontend wheel by copying `dist` into `comfyui_frontend_package/static`
and running its Python build backend. The official 1.61.13 wheel SHA-256 is
`89bff2581d4b7332a64b62bbd32927e4a9ed9b812f85627d8e36fa26b53e40d3`.
A modified wheel would need a distinct PEP 440 version, pinned Python 3.12+
build prerequisites and coordinated changes to Core's exact requirement and
the two Docker metadata assertions. It would also need separate provenance
and corresponding source. The local override avoids replacing the stock
distribution, and it avoids using `--front-end-version`, which can fetch a
frontend from GitHub and can fall back to bundled assets.

[Official PyPI metadata](https://pypi.org/project/comfyui-frontend-package/1.61.13/),
[upstream wheel package](https://github.com/Comfy-Org/ComfyUI_frontend/tree/bbd4f88a9dd8e0f91d7b027d3f44b578b170e560/comfyui_frontend_package).
