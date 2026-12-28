# ADR: Package the optional-reference App Mode runtime

## Context

An optional reference needs the native Python node and a frontend that recognizes
the declared empty choice. ComfyUI 0.48.0 pins stock `comfyui-frontend-package`
1.61.13. Both custom images verify that distribution during build. The unmodified
frontend 1.61.13 and 1.62.1 limit the visible App Mode picker to the stock media
node map. The newer tag is `939939459edbd81da5770c8b9a7804d7aa02ed8d`; the reviewed
frontend remains based on the Core-paired 1.61.13 pin.

## Decision

Build the reviewed frontend with upstream's frozen pnpm workspace and consume
its site using Core's `--front-end-root` override. The standard and CUDA recipes
both publish their `app-mode-enabled` target. The existing stock target remains
the default for direct builds. Both packaged variants share a small Python
launcher that replaces itself with the original Core command. The official
frontend wheel, Gallery settings, Python and Torch versions and existing
model paths carry forward in both targets. The two extensions are packaged outside stock discovery.

The workflow in this repository verifies the pinned upstream frontend commit and
builds one identical content manifest per variant on the existing image matrix.
Each image verifies the complete manifest, the two pinned node sources, the
license and activation configuration with networking disabled. The isolated
Chromium fixture serves those bytes from the same
image config witnessed by the native CPU queue.

The original [carrier Dockerfile](../../tools/optional-reference-node/candidate/Dockerfile)
remains available for a manual historical comparison against signed v1.7.0.
The canonical matrix builds the current release overlay on the exact signed
v1.8.0 stock carrier for each image variant. Each lock binds its annotated
tag, commit, manifest, and ordered OCI layers. It checks that the stock
recipes, configuration, Gallery inputs, and ignored paths still match that
commit. A future stock change requires its own reviewed and signed stock
carrier before advancing the overlay's lock. The private workflow and its inputs remain in private custody.

[Core CLI](https://github.com/Comfy-Org/ComfyUI/blob/96489a738aa2b10cf8505d63348543d5d9e0595a/comfy/cli_args.py),
[Core frontend manager](https://github.com/Comfy-Org/ComfyUI/blob/96489a738aa2b10cf8505d63348543d5d9e0595a/app/frontend_management.py),
[latest checked stock frontend](https://github.com/Comfy-Org/ComfyUI_frontend/blob/939939459edbd81da5770c8b9a7804d7aa02ed8d/src/components/builder/useLoaderDropIndicator.ts).

## Reproducible input and assembly

1. In a disposable Linux workspace, verify upstream frontend commit
   `bbd4f88a9dd8e0f91d7b027d3f44b578b170e560` and apply the reviewed frontend
   patch after checking SHA-256
   `fa44b111498e9136f3ae46f035d9f3ab34cfdf3d71ae1e511598218074591d14`.
   Require the product tree `87f441fac51ef8520e7231b0701d43713f6a083e`.
   Apply the separate compiler-condition patch with SHA-256
   `18ef9610e744aedb864f4f09fce2f79b2d5b55fccd8ac7fc5cd9f7c8600ba81e`.
   Require final tree `a727f9642c9eaab007d58b4f82955d958a92c223` and unchanged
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
3. Run the locked Vue CLI package-reference build and stock app typecheck
   described below, followed by upstream's `pnpm run build:dist` with `DISTRIBUTION=localhost`,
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
  -t local-only/comfy-app-mode-r4:a727f964 \
  -f tools/optional-reference-node/candidate/Dockerfile "$assembly"
```

For a current source build, use the verified packet as a named context. Select
either canonical Dockerfile and build its opt-in target.

```bash
docker buildx build --load \
  --target app-mode-enabled \
  --build-context "app-mode-packet=$verified_packet" \
  --build-context "stock=docker-image://$verified_carrier_digest_reference" \
  --build-arg "FRONTEND_MANIFEST_SHA256=$verified_frontend_manifest_sha256" \
  --tag local-only/comfy-app-mode:review \
  --file "$canonical_recipe" .
```

Use the existing registry identity if the verified carrier is absent from the
admitted builder. The candidate build reads that immutable carrier and uses
only the local assembly packet. No registry write or release step is required.

[Node v26.8.2 checksums](https://nodejs.org/dist/v26.8.2/SHASUMS256.txt),
[pnpm 12.23.0 registry metadata](https://registry.npmjs.org/pnpm/12.23.0),
[upstream packaging recipe](https://github.com/Comfy-Org/ComfyUI_frontend/blob/bbd4f88a9dd8e0f91d7b027d3f44b578b170e560/.github/workflows/release-pypi-dev.yaml).

## Verification and release boundary

The ordinary [PR matrix](../../.github/workflows/deploy-to-gcp.yml) and
[signed-tag build matrix](../../.github/workflows/reusable-build.yml) use the
same [builder](../../.github/actions/app-mode-prepare/action.yml) and
[witness](../../.github/actions/app-mode-qualify/action.yml). The PR matrix has
contents-read access and retains the existing 25-minute cap and runner count.
The release uses the same matrix as previous signed releases and keeps the
same cap. Two image jobs at the cap cost $0.60 gross at $0.012 per minute before
the public standard-runner allowance. The existing limits remain the budget,
and actual extended matrix wall time requires measurement in the first run.

The regular image checks retain default Gallery and mounted node verification.
They also start the same tested OCI config again with the feature at its image
default, checking both App Mode node schemas are absent after opt-in qualification.
The opt-in fixture serves the patched frontend on isolated loopback and verifies
real node registrations and native CPU queues. It uses synthetic files for the
stock and optional upload controls, clear, preview, reopen and definition
refresh. It exercises the upstream returning-user context. First-use onboarding
and the full private model-bearing workflow require independent acceptance.

### Frontend build and browser isolation

The hosted runner verifies and loads the chosen stock image and the Linux/amd64
Playwright 1.63.0 Noble image by digest. The browser image manifest is
`sha256:bc6ab0d6d44ff4826e4cb8c1e6d801e185bfc42bb0753f8e2a30efc70db054c7`.
Its compressed layers total 955,790,767 bytes. The runner checks at least
45 GiB free in both Docker storage and runner scratch after both pulls and
before executing package code. Preserve this floor if the OCI exporter needs
another copy of the base. Record actual allocation and remaining room before
treating hosted qualification as complete.

The reviewed Git tree and pinned tools enter containers through read-only
mounts. The dependency-fetch phase gets the lock, workspace metadata and
patches with scripts and pnpmfile disabled, plus one scoped writable store.
The build phase uses that store read-only, with networking disabled and its
own writable build directory. Neither phase gets the repository checkout,
Actions command files or Docker socket. The host checks the contained output
and generates the frontend manifest after the guest closes.

The browser harness uses the lock-pinned Playwright packages independently of
the frontend's writable dependency installation. Chromium shares only the
owned Core fixture's network namespace and uses separate mounts and process
space. Guest output stays off the workflow command stream. The host releases
the fixtures and records the results only after their checked exits.

### Publication and artifact custody

Each credential-free qualification job exports one build to both the local
Docker store and an OCI layout. It binds the manifest's config digest to the
image actually used for CPU, Chromium and the default-startup check. The seal
checks the exact ordered inherited layers and uncompressed diff IDs, preserved
stock runtime fields, and the expected launcher, environment and label changes.

A separate verifier job retains contents-read and Actions-read permissions. It
validates the same-run artifact ID, digest, source commit and declared byte
limit. It checks the signed carrier, manifest and each delta file against
the qualification receipt and config. Streaming verification binds each new
gzip blob to its tested diff ID within a 256 MiB expansion limit.

Only the publisher receives the registry identity. A clean runner validates
the verifier's bounded approval, independently checks the same GitHub artifact
identity, then matches its downloaded files to the approved hashes. The job
uses inline data checks and pinned actions and tools. It does not check out
repository code, load or execute an image, or run its dependencies.
It resolves the existing base blobs in the
same authorized repository and publishes with ORAS v1.3.0. The registry client
is a CNCF project under Apache-2.0, with 2,530 GitHub stars at selection
(the adoption threshold is 1,000). Its official Linux archive is pinned by
SHA-256. A mismatched immutable tag stops publication. An exact matching tag
can be retained on resume. Every immutable alias is read back by manifest
digest. GitHub Release creation and floating promotion remain gated on both
variants. The previous signed images remain available for rollback.

The base images already account for 11,702,870,832 compressed layer bytes
combined. Full-image transfer would exceed the repository cache's nominal
10 GB, and GitHub Actions storage shares the account's Packages allowance.
The handoff uses the existing GitHub Actions artifact mechanism and only sends
the OCI delta, with one day of retention. The hard limit is 64 MiB per variant,
plus at most 64 KiB archive overhead per artifact. The account's existing storage
allowance and budget settings govern the transfer. Repository artifact totals
alone do not establish account-wide headroom. At the
maximum this is less than $0.0012 gross per run at $0.25 per GB-month for one day.
The configured standard jobs add no new cloud service. The full comparable
runner maximum is 82 minutes or $0.984 gross at $0.012 per minute, and standard
public GitHub-hosted runner compute is covered by the provider's public
allowance. If GitHub rejects the upload or the exact layer prefix or declared
cap fails verification, publication stops before registry authentication.

[GitHub Actions artifact storage](https://docs.github.com/en/billing/concepts/product-billing/github-actions),
[Docker multiple exporters](https://docs.docker.com/build/exporters/#multiple-exporters),
[ORAS v1.3.0](https://github.com/oras-project/oras/releases/tag/v1.3.0).

### Qualification container logs

Use Docker's local logger with a 2 MiB limit and one file for the startup probes,
frontend preparation, native CPU service and Chromium witness. Set
`compress=false` explicitly and verify all three options before starting the
container. Moby enables compression for the local logger by default and rejects
it at startup when only one file is retained. The startup comparison reproduced
this failure on both Ubuntu runners before the shell executed. Only fixed
diagnostic categories leave the frontend containers.
[Local logger configuration in Docker Engine 29.4.2](https://github.com/moby/moby/blob/d3298094ac5111e5d67517a252d291d27543e408/daemon/logger/local/config.go).

Report image inspection, container creation and container inspection failures
before a startup receipt exists. Keep the 12-second create and 8-second inspect
limits. Report the command's exit and fixed Docker stderr layers without raw
daemon output. A timeout with no classified layer identifies only the phase.
The hosted Ubuntu 26.04 failure after a successful image pull did not provide a
detached receipt, so the daemon cause remained unresolved.

Assign each detached and attached probe a name derived from the private
job scratch directory. If Docker times out before returning an ID, check for
that exact name and the expected owner label before removal by ID. When an ID
is known, verify its name and label before removal. Keep the three-second
limits on lookup, removal and absence checks. A missing record after a
timeout is `not-observed` at cleanup time. A foreign, ambiguous or unreachable
record is `unverified` and the probe does not remove it. These receipts
preserve the original probe failure.

### Offline dependency installation

Use pnpm's content-addressed and virtual stores together. Fetch receives only
the signed lock, workspace configuration and patch files. It places both stores
at the same container paths used by the network-disabled build. The build
extracts the signed source separately, copies only the store directories,
then rechecks the lock and workspace blobs before frozen offline install.
Fetching never runs package lifecycle or pnpmfile scripts. The install keeps
the upstream lifecycle settings inside the network-disabled container.

The default pnpm metadata cache follows `HOME`, which is disposable in both
containers. Give fetch and install the same dedicated cache path and transfer
only the three public npm registry mirrors that pnpm 12.23.0 uses for abbreviated,
full and filtered full packuments. Inventory all mirrors before copying regular
JSONL files, with combined limits of 16,384 files, 768 MiB and 32,768 directory
entries. The previous 512 MiB allowance rejected the pinned workspace. Its
stock lockfile-only verification alone produced about 599 MiB of public metadata.
Report byte-limit rejection as a fixed category without logging cache paths.
Promote the cache only after staging succeeds. Preserve lockfile and
release-age checks while excluding arbitrary verifier caches, private registries
and executable caches.

The public packument mirrors alone can be incomplete. pnpm can use an npm
attestation timestamp when online, then needs the full packument to verify the
same entry offline. The connected stage receives the exact signed workspace
manifests and runs a script-free frozen lockfile-only install to let pnpm verify
the complete importer scope. Start that verification with an empty verdict file
and seal only its fresh native record with the job identity, version, lock,
workspace manifests and policy. The offline stage checks the seal, then lets
the same pnpm version decide whether the lock and active policy match its record.
No shared cache or trust-lockfile override participates. Check the pinned
binary's version in a fresh directory under the offline container's private
`/tmp`. Reject ancestor project manifests or configuration. This probe avoids
workspace pin discovery, which can consult package metadata even during version
reporting. Seal verification and the frozen install still run against the exact
workspace, with the pinned upstream engine lock unchanged.
[pnpm's pinned version pre-command](https://github.com/pnpm/pnpm/blob/2939f3827a5cfc0de8d1c4b678c7fae58a04cb9e/pnpm/crates/cli/src/cli_args/pre_command/execute.rs).
[pnpm's workspace offline verification fix](https://github.com/pnpm/pnpm/pull/18410).
[Exact pnpm metadata cache implementation](https://github.com/pnpm/pnpm/blob/2939f3827a5cfc0de8d1c4b678c7fae58a04cb9e/pnpm/crates/resolving-npm-resolver/src/fetch_full_metadata_cached.rs).

Run upstream's typecheck and distribution build as separate commands inside
the same network-disabled sandbox. These aliases keep the typecheck and Vite
configuration from the pinned workspace's combined build. Phase-specific
exit codes and bounded cgroup memory checkpoints distinguish typecheck from
bundling after an OOM. Print captured checkpoints together after the failed
phase so verbose tool output does not displace earlier samples from the
bounded log tail. Each checkpoint reports current and cumulative peak bytes,
the cumulative OOM-kill count, and the anonymous, file and shared-memory
charges. The Linux file charge includes shared memory. Compare these values
as categories, without adding shared memory to file again. The host displays
at most the last valid numeric receipt per known checkpoint. Guest receipts
are advisory.
A process can emit a matching marker, and a whole-container OOM can leave
none. Use Docker's OOM state as the primary evidence of a cgroup kill.

During the native bridge investigation, distinguish evidence about its two compilers before
changing another memory setting. The pinned wrapper finishes the stock
workspace declaration build before starting the native bridge. The host
samples the owned build container's process table at most once per second
within the sandbox deadline. It retains only the largest observed RSS of the
stock compiler under that wrapper. The host also checks for the bridge's
exact initialization banner inside the guest's stderr typecheck boundaries.
Keep the banner and both anchors on stderr and discard stdout in this
classifier. Docker can return the two streams out of emission order.
It reports a fixed observation and an RSS sample in KiB. `stock-sampled`
establishes that the stock compiler ran and `native-init-observed` indicates
that the bridge likely initialized. Both are advisory: an incomplete sample
or rolling log can leave `unknown`, a sample cannot identify the killed
process, and a banner cannot measure the V8 and Go heaps separately. No
process arguments or guest log text appear in this receipt.

[Docker process table reference](https://docs.docker.com/reference/cli/docker/container/top/).

Sample each runtime during the native phase before choosing a memory change.
Use Go's garbage-collection and scavenger counters and Node's in-process
inspector heap-usage query on the pinned compiler isolate. The observer is a
Node preload because that API needs the existing Node process. It selects the
exact wrapper under the signed App Mode workspace by its working directory
and resolved entry-point path. It opens no
listener or transport, runs in an unreferenced worker, issues at most one
query at a time, and emits bounded numeric records. Compare each V8 sample
with process RSS and contemporaneous cgroup memory. Go and V8 counters
describe different heaps. Keep process exits and Docker OOM state authoritative
and leave a missing, ambiguous or torn trace unknown. Keep runtime settings,
image, compiler commands and resource ceilings unchanged. The diagnostic emits
no process arguments, raw traces, report files or heap dumps.

[Pinned Node inspector and Worker](https://github.com/nodejs/node/blob/v26.8.2/doc/api/inspector.md)
· [Pinned V8 heap usage fields](https://github.com/nodejs/node/blob/v26.8.2/deps/v8/include/js_protocol.pdl)
· [Go runtime trace fields](https://pkg.go.dev/runtime).

Scope a 4 GiB V8 old-space limit to the original typecheck command. The
upstream workspace default is 8 GiB, beyond the sandbox's 6 GiB total.
A scoped pnpm setting takes precedence over that workspace default while
preserving its webstorage flag. It applies to the stock declaration build
and the Node portion of the application typecheck. The application checker
also uses an in-process Go bridge with a separate native heap. The Vite
bundle keeps the upstream options. Verify the complete typecheck and bundle
under the same sandbox limits before treating this as an OOM remedy.

### Explicit stock app typecheck

The native application checker exhausted the build cgroup even with its 4 GiB
Node old-space setting. The stock Vue CLI already owns the preceding package
declaration build. Select that same locked Vue CLI with its default
TypeScript compiler for the App Mode application check. Retain the package
references in `tsconfig.packages.json`. The historical direct
`--noEmit --project tsconfig.json` exhausted the V8 limit. Check the same
application root with `--noEmit --project tsconfig.app-mode-declarations.json`.
The derived configuration adds only a TypeScript resolver condition for the
design-system declarations. Vite continues to resolve the original runtime
exports. The lock, frozen offline install, Vue template checking and every
other app compiler option carry forward.

The [production gate](../../.github/actions/app-mode-prepare/check-declarations.sh)
verifies the signed project-reference output paths and emits fresh design-system
declarations. The frozen install runs the upstream root prepare lifecycle, which
may populate the original workspace declaration directories and caches.
Accept those existing paths only with their expected physical node types.
Require the separate condition-specific design-system output to be absent. It checks their full transitive declaration closure, verifies the
conditional resolution of inventoried exports, compares the baseline and
derived compiler input lists to preserve other application sources, and checks
the application through the derived configuration. This validates the
design-system boundary. Full diagnostic parity and cold memory qualification
require separate evidence.

The strict closure has two additional declaration roots. VueUse's published
types reference the Web Bluetooth globals from its locked
`@types/web-bluetooth@0.0.21` dependency. Reka UI 2.11.0 imports
`DayOfWeek` from `@internationalized/date` 3.12.2 and forwards it to
`getDayOfWeek`. Adobe exposes the weekday domain through that function
signature. The compile-only adapter derives the alias from the signature
and binds it to the physical declaration that Reka resolves through its
locked dependency. It does not require a public pnpm hoist. A pin change requires rechecking the adapter. Keep `skipLibCheck: false`,
the frozen lock and the original runtime exports.
[Adobe source](https://github.com/adobe/react-spectrum/blob/791377f0ad2093fb6ad36582e403289f13b0376b/packages/%40internationalized/date/src/queries.ts) ·
[Reka source](https://github.com/unovue/reka-ui/blob/4dc1a2304e95fb97d642f24d8419359bfc3d2e85/packages/core/src/date/calendar.ts).

Resolve both phases through the installed `vue-tsc` 3.3.11 and TypeScript
6.0.3 inputs from the verified frozen lock, with the pinned Node interpreter.
Read the identity from the actual CLI and its resolved TypeScript peer with
Node's own module resolver. Keep this probe within the installed toolchain's
existing dependencies and run it before either compilation phase.
Keep the 4 GiB old-space limit and existing webstorage flag for each compiler
process. Require successful package declarations before app checking and
successful app checking before the existing Vite build. A compiler error or
identity mismatch fails the typecheck stage. There is one explicit app compiler
and no automatic compiler switch. Record the selected identity, declaration condition and phase
arguments in the packet provenance. Keep bounded process and cgroup failure
diagnostics, including the advisory native observer projection for interpreting
historical or unexpected native markers, with Docker OOM as authoritative.
For stock checks, report the last verified phase transition from an ordered,
fixed stderr marker sequence covering compiler identity, declarations and the
application. A start without a terminal transition establishes entry into a
phase only. An incomplete or malformed sequence stays unknown. The marker
write cannot change the compiler or wrapper exit.

A reduced offline Linux comparison showed matching accepted and rejected Vue
template and TypeScript diagnostics from the locked app compiler paths.
The production acceptance requires both exact hosted image variants to finish
the full declaration build, application check and Vite bundling under the
unchanged 6 GiB sandbox, then verify the packaged asset and qualification
receipts. The reduced result cannot establish declaration equivalence,
full-graph diagnostics or memory fit. Keep the earlier native failure receipt
and defer image promotion until the exact hosted checks have completed.

The lock-pinned `ffmpeg-static@5.3.0` lifecycle expects an FFmpeg binary from
release `b6.1.1`. The previous connected fetch performed that download.
Prepare its pinned Linux x64 asset as data. Verify its compressed hash before
decompressing through a time and byte limit, then check the exact raw size and
hash before making it executable. Expose it through the supported `FFMPEG_BIN` override
in the offline build. This allows the installer to use the existing executable
without attempting its download path. Keep this tool in the read-only build
toolchain, outside the packaged frontend site. esbuild 0.28.2 and the Linux
GNU oxide and oxc-resolver native packages remain covered by the signed
pnpm lock and the same offline install.
[Exact pnpm fetch implementation](https://github.com/pnpm/pnpm/blob/2939f3827a5cfc0de8d1c4b678c7fae58a04cb9e/pnpm/crates/cli/src/cli_args/fetch.rs) ·
[FFmpeg asset release](https://github.com/eugeneware/ffmpeg-static/releases/tag/b6.1.1).

### Typecheck memory budget

The stock application check exhausted the 4 GiB V8 old-space allowance under
the 6 GiB sandbox after the declarations phase passed. A diagnostic on the
pinned frontend and compiler succeeded at an 8 GiB old-space allowance with
a reported peak of 6,792,096 KiB, which exceeds the approved sandbox budget.
Retain the 6 GiB no-swap sandbox and full application and bundle checks.
Qualification requires a completed, independently measured cold run under
that limit for both variants. Additional memory is diagnostic only.

#### Amendment 2026-12-22: application check old space is 5.5 GiB

Run 50717358342 reached the application check for the first time after the
declaration roots were closed, and both variants failed there with the V8
heap limit at 4 GiB. The failure is a real heap requirement, not a type cycle
introduced by the closure fixes. A cold reproduction of the exact pinned
frontend (commit `bbd4f88a`, both patches, frozen install, Node 26.8.2,
vue-tsc 3.3.11, TypeScript 6.0.3) ran the production gate in a network-disabled
container with `--cpus 2 --memory 6g --memory-swap 6g`:

| Old-space limit | Container limit | Result | Cgroup peak |
| --- | --- | --- | --- |
| 4096 MiB | 6 GiB | heap limit (CI run 50717358342) | 6.44 GB |
| 5120 MiB | 6 GiB | heap limit after 205 s | 5.82 GB |
| 5632 MiB | 6 GiB | passed in 227 s, no OOM kill | 6.32 GB |
| 6144 MiB | 8 GiB | passed in 214 s | 6.36 GB |

The program has 10,464 files, so the need lies between 5 and 5.5 GiB. The
cgroup peak includes reclaimable file cache. Set the old-space limit of the
application check to 5632 MiB inside the unchanged 6 GiB, no-swap sandbox. This
supersedes the 4 GiB limit for that phase only: the package declaration build
keeps 4096 MiB, and the Vite bundle keeps the upstream options. Alternatives:
raising the sandbox to 8 GiB would change the approved budget for both
variants; excluding tests and stories from the derived configuration would
drop checked application sources; incremental builds do not help a cold CI
run, which has no prior build information. The packet provenance records both
old-space settings. The hosted run on both variants remains the qualification
evidence, including the bundle phase under the same limit.

### Registry egress ordering

Context: ten consecutive pull-request runs failed on 14 and 15 December 2026
before anything used the stock carrier (more than 10 GiB per matrix job, billed
as registry egress). Nine of them had already pulled it in both matrix jobs:
seven failed in the frontend typecheck, one in the metadata handoff and one in
the frontend build. The tenth stopped on a probe timeout before any carrier pull.
About 98 GiB of egress on 14 December matched four such runs of two jobs each.

Decision: `app-mode-prepare` pulls the carrier in its last step, after the
toolchain, the frontend build and the packet assembly, and measures capacity
there with both exact images loaded. A failure in any earlier check costs no
carrier egress.

Alternatives: caching the carrier in the Actions cache (rejected: exceeds the
per-repository cache limit); mirroring the carrier to a registry on the runner's
own network (a separate owner decision, no spend change here); running the
frontend build in a job that precedes the matrix (larger restructuring of the
reviewed action).

Consequences: a passing run still pulls the carrier once per matrix job; only
failing runs get cheaper. A capacity shortage is detected after the frontend
build instead of before it. Verification: `tests/test_app_mode_qualification_boundary.py`
asserts the carrier step is last, follows assembly and measures capacity after the pull.

### Activation and rollback

Set `COMFYUI_APP_MODE_ENABLED=true` on the packaged image when qualifying an
isolated opt-in instance. The native release witness uses this same setting
with the standard container command. An omitted setting or `false` starts
stock Core with the original arguments. Other setting values fail at startup.

Core first loads its stock `extra_model_paths.yaml`, then applies explicitly
supplied configurations in order. Keep prior path arguments and mounts in place.
The launcher appends the packaged custom-node directory with ordinary search
priority after any existing additional configurations. It rejects a second
copy of its configuration or an explicit frontend override while enabled.
Inspect the rendered deployment for duplicate copies of the same node
packages. Input, output, user, model and catalog locations follow their existing
settings. Use a reviewed scoped restart with the feature setting. To reverse
the opt-in, set it to `false` or remove it and reapply the verified specification.
Keep the previous image digest for image rollback and exercise stock startup,
Gallery darkness and the existing storage and mobile contracts before expanding
exposure.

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
