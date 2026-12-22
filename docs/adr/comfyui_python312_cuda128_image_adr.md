# Python 3.12 and PyTorch 2.10.0 CUDA 12.8 ComfyUI Image Upgrade

## Context

Both active Dockerfiles in this repository (`images/Dockerfile` and
`images/comfyui-cuda12.8-cudnn9-runtime/Dockerfile`) previously built on
`pytorch/pytorch:2.7.1-cuda12.8-cudnn9-runtime` (Python 3.11) and checked out
floating ComfyUI `master` with unconstrained `torch`, `torchvision`, and
`torchaudio` dependencies.

Three operational requirements drove this upgrade:

1. **Python `>=3.12` floor**: extensions and tooling require Python 3.12 or
   newer, while preserving CUDA 12.8 / cuDNN 9 compatibility without changing
   the GPU runtime family.
2. **Pull-request build validation without OIDC/registry credentials**:
   `deploy-to-gcp.yml` previously routed every pull request into
   `reusable-build.yml` with `id-token: write` and unconditional Google Cloud
   Workload Identity authentication (`push: true`). Any pull request without
   publish permissions (Dependabot, fork PRs, or build-only validation) failed
   before Docker Buildx could run, and granting `id-token: write` to PR jobs
   unnecessarily exposed GitHub OIDC token variables to PR-controlled code.
3. **Signed, non-overwriting release publication**: `.github/workflows/semantic-release.yml`
   previously ran `semantic-release` on `push` to `main`, creating unsigned
   lightweight tags, failing to push `refs/notes/semantic-release`, and
   overwriting the last published version tag (`1.3.0`, `1.3`, `1`, `latest`)
   on non-release commits.

## Decision

1. **Pin the first-party PyTorch 2.10.0 / Python 3.12 / CUDA 12.8 / cuDNN 9
   base image by manifest digest** in both active Dockerfiles:
   `pytorch/pytorch:2.10.0-cuda12.8-cudnn9-runtime@sha256:b85566342b86d13a67712e9315d40cdc2dad7f8d86df1aff3831f80835edbcca`
   (Ubuntu 24.04, `/usr/bin/python` -> `python3.12`).
2. **Install Ubuntu 24.04 system and build packages** needed by ComfyUI and
   common native extensions: `git`, `curl`, `libgl1` (replacing removed
   `libgl1-mesa-glx`), `libglib2.0-0`, `build-essential`, `cmake`, plus the
   `/usr/local/lib/libcuda.so` GNU ld linker script (`GROUP ( libcuda.so.1 )`).
   These extend the minimal `git`-only base layer previously in `main`.
3. **Digest-pin `uv` (`ghcr.io/astral-sh/uv:0.12.5@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1`)**
   and install Python dependencies using `--break-system-packages` for Ubuntu
   24.04 PEP 668 compatibility.
4. **Pin ComfyUI `v0.48.0` exact commit**
   `96489a738aa2b10cf8505d63348543d5d9e0595a` and verify `git rev-parse HEAD`
   during the image build.
5. **Constrain the CUDA 12.8 wheel family** via `config/constraints-cu128.txt`
   (`torch==2.10.0+cu128`, `torchvision==0.25.0+cu128`,
   `torchaudio==2.10.0+cu128`) and `--extra-index-url https://download.pytorch.org/whl/cu128`
   with `--index-strategy unsafe-best-match` so ComfyUI and shared extension
   dependencies (`av`, `pyhocon`, `sageattention`, `diffusers`, `bitsandbytes`,
   `omegaconf`, `opencv-python-headless`, `plyfile`, `ftfy`, `scikit-image`,
   `trimesh`) cannot downgrade or replace the GPU packages. Verify exact
   `+cu128` versions on `torch`, `torchvision`, and `torchaudio` at build time.
   Trade-off: `--index-strategy unsafe-best-match` and unlocked transitive/extra
   packages allow newer non-PyTorch wheel revisions across builds; a follow-up
   lockfile with hashes can tighten full transitive reproducibility without
   blocking the Python 3.12 runtime upgrade. Both images continue to run as
   `root` to preserve existing host volume permissions for `/data`.
6. **Preserve image-specific compatibility and mount contracts**:
   - Keep `/stable-diffusion`, `/stable-diffusion/custom_nodes`,
     `config/extra_model_paths.yaml` (`base_path: /data`,
     `custom_nodes: config/comfy/custom_nodes`), and the default entrypoint
     (`python -u main.py --listen --port 7860 --enable-manager`).
   - `images/comfyui-cuda12.8-cudnn9-runtime/Dockerfile` retains system
     `comfy-cli` installation (`uv pip install --system`), while
     `images/Dockerfile` retains `uv tool install comfy-cli`. Both variants
     install Hayden's `markdownify` dependency. The single Hayden Model
     Manager provider comes from the persistent custom-node mount.
   - Stage the [Registry-active Hayden 2.8.5](https://registry.comfy.org/nodes/comfyui-model-manager)
     source and release web assets with `uv run --project tools/hayden-bundle
     --locked hayden-bundle <new-staging-directory>`. The staging tool checks
     both archive hashes and applies the local compatibility patch.
     An absent or blank optional preview skips retrieval and preserves task
     creation. Interrupted downloads require a strong ETag bound to the
     source URL. HTTP 206 responses must match that validator and the
     requested byte span. With no supplied SHA-256, restart when a redirect
     changes the effective resource. Store URL digests in the partial file
     metadata. A full HTTP 200 response replaces the partial file. Verify a
     supplied SHA-256 before publishing the completed file to the model picker.
     The browser form sends provider hashes as JSON text. Normalize that
     field before creating the download task. An empty object or the
     browser's `null` and `undefined` sentinels represents an absent checksum.
     Reject malformed or duplicate data before acknowledging task creation
     or resume. Keep historical task listing and deletion available when
     a saved task has invalid hash metadata.
     During controlled rollout, update only code and public frontend assets in
     the persistent addon directory. Keep existing provider settings and task
     files in place. Verify the task route, frontend extension and completion
     of a representative model download after startup. Preserve the previous
     source and image digest for rollback.
   - Resolve the [Manager requirements pinned by ComfyUI v0.48.0](https://github.com/Comfy-Org/ComfyUI/blob/96489a738aa2b10cf8505d63348543d5d9e0595a/manager_requirements.txt)
     with both image variants' runtime requirements and CUDA constraints.
     Manager 4.6 exposes the current frontend API with its default launch mode.
     Its [custom-node policy](https://github.com/Comfy-Org/ComfyUI-Manager/blob/4f43344425839148ad345f73f10f827b1f308246/comfyui_manager/__init__.py)
     skips the mounted legacy `comfyui-manager` directory before import when
     the core Manager is enabled. The legacy directory remains available to
     the previous digest for rollback. Both Manager versions resolve settings
     under `<user_directory>/__manager` on the pinned core, so this upgrade
     needs no separate configuration migration. Hayden's `comfyui-model-manager` and
     Comfy Mobile Link use independent custom-node names and mounts.
     Retain the mounted-node dependencies under the same CUDA constraints
     and pin the Python uv package to the image's uv CLI version.
     The CPU smoke verifies `/api/v2/manager/version`, the frontend's
     `supports_csrf_post` capability, and a mounted legacy-name fixture
     alongside a regular mounted node.
   - Resolve the missing Python dependencies for [ComfyUI-WanVideoWrapper](https://github.com/kijai/ComfyUI-WanVideoWrapper)
     in both image variants under the existing Torch and CUDA constraints.
     The Apache-2.0 project has 6,852 GitHub stars as of 2026-12-05, above
     the 1,000-star adoption threshold. Its dependency set is verified using
     the active [Comfy Registry 1.4.7 release](https://registry.comfy.org/nodes/ComfyUI-WanVideoWrapper).
     Use the image's existing headless OpenCV build for the wrapper's `cv2`
     imports. The smoke test checks the published ZIP's SHA-256 before mounting
     it as an isolated test fixture and queries representative nodes from all
     five required registration groups. Models and optional GPU nodes have
     their own runtime acceptance checks.
     Accelerate (9,965 stars) and PEFT (21,950) come from Hugging Face under
     Apache-2.0. GGUF is the MIT-licensed Python package from llama.cpp
     (137,488 stars), and Google maintains BSD-3-Clause Protobuf (72,213).
     The wrapper specifically depends on pyloudnorm (MIT, 796 stars) for
     loudness normalization, so the complete dependency set retains it.
   - The complete, verified node snapshot belongs in the persistent custom
     node mount. Restore a partial mount through a separately verified
     snapshot installation that preserves the previous directory for rollback.
     Image dependency updates alone cannot repair missing node source files.
7. **Isolate PR validation from OIDC credentials and build-context secrets**:
   - `.github/workflows/deploy-to-gcp.yml` grants only `permissions: contents: read`
     at top level and on `build-pr-images` (no `id-token: write`, no secrets),
     allowing Dependabot and fork PRs to build and smoke-test both Dockerfiles
     locally without exposing OIDC tokens.
   - `scripts/verify_image_smoke.py` verifies static runtime versions (`+cu128`,
     Python `>=3.12`, pinned ComfyUI commit) and starts the container on its
     real default port (`7860`, bound to `127.0.0.1:0`) with `--cpu`, read-only
     `/data:ro`, `--tmpfs /stable-diffusion/user`, and `PYTHONDONTWRITEBYTECODE=1`,
     capturing container logs on any error and failing if `docker rm -f` fails.
   - `.dockerignore` and `.gitignore` exclude `gha-creds-*.json` and non-image
     directories so Google Auth files cannot enter Docker build contexts.
   - Non-PR branch pushes (`develop`, `staging`, `release/*`) call
     `reusable-build.yml` with explicit `checkout_ref: ${{ github.sha }}` and
     publish only immutable timestamped branch tags (no floating aliases).
8. **Publish versioned releases exclusively from agent-signed annotated SemVer tags**
   in `.github/workflows/semantic-release.yml`, `.github/workflows/reusable-build.yml`,
   and `scripts/release_verify.py`:
   - Triggers only on pushed SemVer tags (`vX.Y.Z`), removing unsigned
     push-to-main `semantic-release` automation and non-release overwrites.
   - `scripts/release_verify.py verify-tag` fails closed unless the tag is an
     annotated PGP-signed tag verified cryptographically against the pinned
     dedicated agent public key in `docs/agent-signing-public.asc` (primary
     fingerprint `1AF0DEB701E00FAAC58A16388BA5BDD9DF9E6EBD`, rejecting human or
     unknown signers), passes GitHub API verification (`verified=true`,
     `reason=valid`, `.tag == TAG`, `.object.sha == commit_sha == GITHUB_SHA`),
     is reachable from `origin/main`, and has no existing GitHub Release (HTTP 404).
   - Floating aliases (`latest`, major, minor) and `--latest` on GitHub Release
     are published only when the tag is strictly the highest SemVer tag and
     sits at `origin/main` HEAD, preventing stale or backport tags from rolling
     `latest` backward.
   - Every downstream release job checks out the exact verified `commit_sha`.
   - `reusable-build.yml` builds and runs `scripts/verify_image_smoke.py` BEFORE
     authenticating to GCP, removes any overwrite bypass (`allow_overwrite`),
     checks existing Artifact Registry tags (handling `NOT_FOUND` on brand-new
     packages while failing closed on errors or existing tags), pushes the
     verified build, asserts a valid `sha256:` OCI manifest digest, and records
     sanitized `full_image`, `full_image_by_digest`, and `commit_sha` in
     metadata.
   - `scripts/release_verify.py render-release-notes` verifies exact artifact
     count, matching `commit_sha`/`version`/`tag`, and valid `sha256:` digests
     before `publish-github-release` creates the GitHub Release via
     `gh release create --verify-tag` (decoupled from floating alias updates).
   - A separate serialized `promote-floating-aliases` job updates `:latest`,
     `:major`, and `:minor` via `docker buildx imagetools create --prefer-index=false`
     using the existing Docker OCI writer credentials (preserving direct manifest
     digests without wrapping in an OCI index and requiring no
     `artifactregistry.tags.delete` IAM expansion), then verifies each promoted
     alias resolves to the exact immutable manifest digest.
   - All GitHub Actions in modified workflows are pinned to 40-char commit SHAs
     and pass inputs/outputs via `env:` maps to prevent shell injection.

## Alternatives

- **Keep PyTorch 2.7.1 / 2.8.0 / 2.9.1 official images**: official PyTorch
  Dockerfiles for those releases default to Python 3.11 and fail the Python
  `>=3.12` floor.
- **Keep `semantic-release` on `push` to `main`**: cannot sign tags with the
  dedicated local agent GPG key without storing private key material in CI
  secrets, failed pushing `refs/notes/semantic-release`, and overwrote existing
  version tags on non-release pushes.
- **Accept any GitHub-verified tag signature without pinning the agent key**:
  would allow human-signed tags to pass release gates, violating the agent
  signing boundary. Rejected in favor of pinning `docs/agent-signing-public.asc`.

## Consequences

- Both Dockerfiles produce Python 3.12 + PyTorch 2.10.0+cu128 + ComfyUI
  `v0.48.0` images with build-time and CPU HTTP runtime checks. The
  Python, CUDA and entrypoint contracts carry forward from `v0.11.1`.
- Pull requests (including Dependabot and forks) validate both Dockerfiles
  without OIDC permissions or GCP credentials.
- Merging to `main` no longer auto-publishes unsigned tags or updates
  `CHANGELOG.md` automatically; legacy `package.json` / `.releaserc.json` files
  remain unused until removed in a separate cleanup PR.
- Canonical releases happen by pushing an agent-signed annotated SemVer tag
  (atomically with `main` when releasing), publishing smoke-verified images
  with immutable `@sha256:...` digests in GitHub Releases.
- GPU inference and real model execution remain outside CI and must be verified
  separately during controlled service rollout.

The original native model upgrade used the [published v0.47.0 release](https://github.com/Comfy-Org/ComfyUI/releases/tag/v0.47.0).
Depth Anything 3 arrived in [v0.25.0](https://github.com/Comfy-Org/ComfyUI/releases/tag/v0.25.0),
Qwen Image 2.1 in [v0.37.0](https://github.com/Comfy-Org/ComfyUI/releases/tag/v0.37.0),
and Qwen's RGBA and Fun ControlNet support in [v0.38.0](https://github.com/Comfy-Org/ComfyUI/releases/tag/v0.38.0).
Pinning a published release keeps the core Python modules, node schemas and
workflow template dependencies together. Installing replacement custom nodes on
the earlier runtime would require reconciling those same core interfaces separately.
The previous `v0.11.1` pin remains in the earlier immutable image releases for rollback.

The image keeps the mounted ComfyUI-Manager 3.39.2 dependencies and legacy
addon path. Upstream's integrated Manager is a separate opt-in. Existing
Mobile Link and user addons load from the existing mount. Persist native weights
in a volume mounted at `/stable-diffusion/models`. Put DA3 in `geometry_estimation/`
and Qwen in `diffusion_models/`, `text_encoders/`, `vae/`, and optionally `model_patches/`.
The image declares node support while leaving weight choice, licensing, storage,
and GPU admission to the consuming installation.

## Registry egress

Artifact Registry bills internet egress for every layer a CI runner pulls, and a
ComfyUI image is more than 10 GiB. December 2026 spend showed that pulls made only
to read metadata, or to run work that fails early, dominate the registry bill.

Decision: workflows read image metadata (the `org.opencontainers.image.revision`
label of an existing immutable tag) with `scripts/image_revision.py`, which runs
`docker buildx imagetools inspect` and transfers the manifest and config blob only.
A pull stays for steps that run the image or build `FROM` it, and each such step is
declared with its reason in `tests/test_registry_egress_guard.py` (workflow steps)
or in its script allowlist (the protected-mask verifier pulls inside Python), so a
new pull needs a reviewed reason. `tests/workflow_pull_scan.py` finds pulls by
parsing the workflow YAML and tokenizing each script (chained commands, `sudo`,
`compose pull`, containers started without `--pull never`, `--pull` build flags,
`build-push-action` `pull: true`); mutation cases in the test prove each spelling fails.
The metadata reader was checked against three real registry images: a single
manifest, a multi-arch index, and an image without the label (explicit named error).

Alternatives: pulling and then reading the label locally (rejected: transfers all
layers); `skopeo` or `crane` (rejected: an extra tool to install when buildx is
already on the runner); the Artifact Registry REST API (rejected: credential
plumbing for a value the registry client already reads).

Consequences: resuming an immutable tag costs kilobytes instead of the image size.
Verification: `tests/test_registry_egress_guard.py` covers single-image and index
results, a missing label, unreadable metadata, timeouts and digest-only references.

The qualified App Mode publisher keeps the same no-layer-read requirement
with a stronger resume check. It compares existing immutable aliases with
the independently approved manifest digest, whose verified config already
binds the revision. It reads only manifests and blob descriptors for resume
and rechecks every alias before reporting completion. The registry-identity
job uses the verified same-run approval and cannot run the repository's metadata
reader. See [the App Mode qualification ADR](comfyui_optional_reference_packaging_adr.md).

## Core 0.48.0 qualification

Both variants use the [upstream v0.48.0 release](https://github.com/Comfy-Org/ComfyUI/releases/tag/v0.48.0), which also pins Manager 4.6, Frontend 1.61.13, Comfy AIMDO 0.6.2, and Comfy Kitchen 0.2.43. The PyPI releases publish Linux x86-64 wheels usable on Python 3.12 for both native packages. Core does not request the optional CUDA 13 cuBLAS extra. The image checks installed versions after resolution and retains the existing PyTorch CUDA 12.8 pins. Manager 4.6 includes fixes to keep installed Torch builds when managing node packs. The build still uses the paired upstream requirement, with no install or update hook added.

Rebase and verify both upstream-source patches against the new commit. Validate both image variants with the existing signed-source smoke path, including the Manager 4.6 API, CSRF support, exclusion of the legacy manager, native schemas, mounted addon probes and gallery default-off behavior. Qualify persisted profiles and the App Mode workflow on the resulting digest separately. Keep the signed 1.6.0 image as the rollback point until candidate checks pass.

## Verification

- `tests/test_image_contract.py` verifies both Dockerfiles, `constraints-cu128.txt`,
  `config/extra_model_paths.yaml`, `.dockerignore`/`.gitignore`, PR `contents: read`
  OIDC isolation, smoke-before-auth publish ordering, verified commit checkout
  pinning, absence of workflow shell injection, SHA-pinned actions, and script
  parse/floor/ceiling checks.
- `tests/test_release_and_smoke.py` unit-tests SemVer validation, GPG `VALIDSIG`
  fingerprint extraction, strict `is_latest` ordering, GitHub tag/release API
  binding and non-overwrite errors, metadata `commit_sha`/count/digest
  verification, and `verify_image_smoke.py` log capture and cleanup failure
  propagation.
- `tools/inpaint-run/tests` continues to run in `contract-tests`.
- Pull-request and release CI execute `docker/build-push-action` (`push: false`,
  `load: true`) and `scripts/verify_image_smoke.py` for both Dockerfiles.
- CPU smoke checks the actual `/object_info/{node_id}` schemas for the native
  DA3 and Qwen Image 2.1 workflow nodes alongside the mounted dependency route.
  Apply Fun ControlNet is registered under the upstream ID `ZImageFunControlnet`.
  Its optional `image`, `inpaint_image` and `mask` socket types are verified.
  Unit tests cover absent registrations, HTTP failures and invalid contracts.
  A deployment rehearsal checks the real Manager and Mobile Link addons in a
  disposable container before exposure to persistent mounts or user traffic.
