# Python 3.12 and PyTorch 2.10.0 CUDA 12.8 ComfyUI Image Upgrade

## Context

Both active Dockerfiles in this repository (`images/Dockerfile` and
`images/comfyui-cuda12.8-cudnn9-runtime/Dockerfile`) previously built on
`pytorch/pytorch:2.7.1-cuda12.8-cudnn9-runtime` (Python 3.11) and checked out
floating ComfyUI `master` with unconstrained `torch`, `torchvision`, and
`torchaudio` dependencies.

Two operational requirements drove this upgrade:

1. **Python `>=3.12` floor**: extensions and tooling require Python 3.12 or
   newer, while preserving CUDA 12.8 / cuDNN 9 compatibility without changing
   the GPU runtime family.
2. **Pull-request build validation without registry credentials**:
   `deploy-to-gcp.yml` previously routed every pull request directly into
   `reusable-build.yml` with unconditional Google Cloud Workload Identity
   authentication and `push: true`. Any pull request without publish secrets
   (such as automated dependency updates or build-only validation) failed at
   `google-github-actions/auth` before Docker Buildx could run.

## Decision

1. **Pin the first-party PyTorch 2.10.0 / Python 3.12 / CUDA 12.8 / cuDNN 9
   base image by manifest digest** in both active Dockerfiles:
   `pytorch/pytorch:2.10.0-cuda12.8-cudnn9-runtime@sha256:b85566342b86d13a67712e9315d40cdc2dad7f8d86df1aff3831f80835edbcca`
   (Ubuntu 24.04, `/usr/local/bin/python` 3.12).
2. **Update Ubuntu 24.04 system packages**: replace `libgl1-mesa-glx` (removed
   in Ubuntu 24.04) with `libgl1`, retaining `git`, `curl`, `libglib2.0-0`,
   `build-essential`, `cmake`, and the `/usr/local/lib/libcuda.so` GNU ld
   linker script (`GROUP ( libcuda.so.1 )`).
3. **Pin ComfyUI `v0.11.1` exact commit**
   `b0d9708974f50fce7d2448ac84e9260c87f7ade3` and verify `git rev-parse HEAD`
   during the image build.
4. **Constrain the CUDA 12.8 wheel family** via `config/constraints-cu128.txt`
   (`torch==2.10.0+cu128`, `torchvision==0.25.0+cu128`,
   `torchaudio==2.10.0+cu128`) and `--extra-index-url https://download.pytorch.org/whl/cu128`
   so installing ComfyUI and node dependencies cannot downgrade or replace the
   GPU packages. Verify interpreter, CUDA build, and package imports in a
   build-time check.
5. **Preserve runtime paths and mount contracts**: keep `/stable-diffusion`,
   `/stable-diffusion/custom_nodes`, `config/extra_model_paths.yaml`
   (`base_path: /data`, `custom_nodes: config/comfy/custom_nodes`), and the
   default entrypoint (`python -u main.py --listen --port 7860`). Third-party
   custom nodes remain mounted from persistent volumes rather than baked into
   the public image.
6. **Separate build-only validation from authenticated publication** in
   `.github/workflows/deploy-to-gcp.yml` and `.github/workflows/reusable-build.yml`:
   - `reusable-build.yml` adds `inputs.push` (default `true` so
     `semantic-release.yml` retains identical release behavior) and fails
     explicitly if `push=true` is requested without `WIF_PROVIDER` and
     `GCP_SA_EMAIL`.
   - `deploy-to-gcp.yml` runs fast `contract-tests` first, then passes
     `push: ${{ github.event_name != 'pull_request' }}`.
   - When `push=false`, CI builds and loads the candidate image locally and runs
     `scripts/verify_image_smoke.py` to assert Python 3.12+, PyTorch 2.10.0+cu128,
     ComfyUI `v0.11.1`, preserved paths, `--cpu` HTTP `/system_stats` 200, and
     custom-node discovery from a mounted `/data/config/comfy/custom_nodes`
     directory.
   - Pin all GitHub Actions in the modified workflows to full commit SHAs and
     add `concurrency` and `timeout-minutes`.
7. **Publish versioned releases exclusively from signed annotated SemVer tags**
   in `.github/workflows/semantic-release.yml` and `.github/workflows/reusable-build.yml`:
   - The previous `semantic-release` workflow on `push` to `main` created
     unsigned lightweight tags, failed pushing `refs/notes/semantic-release`,
     and overwrote the previous release tag (`1.3.0`, `1.3`, `1`, `latest`) on
     non-release commits.
   - `.github/workflows/semantic-release.yml` now triggers only on pushed
     SemVer tags (`vX.Y.Z`), fails closed unless the tag is an annotated
     PGP-signed tag verified by GitHub API (`verification.verified == true`,
     `verification.reason == "valid"`), points to a commit reachable from
     `origin/main`, and has no existing GitHub Release.
   - `reusable-build.yml` checks existing Artifact Registry tags before push
     (`allow_overwrite: false`) so immutable version tags cannot be
     overwritten, restricts floating tags (`latest`, major, minor) to explicit
     release callers (`publish_floating_tags: true`), validates and records the
     pushed `sha256` OCI manifest digest in build metadata, and
     `publish-github-release` publishes the GitHub Release via
     `gh release create --verify-tag` with immutable `@sha256:...` digests for
     every built image.

## Alternatives

- **Keep PyTorch 2.7.1 / 2.8.0 / 2.9.1 official images**: official PyTorch
  Dockerfiles for those releases default to Python 3.11 and fail the Python
  `>=3.12` floor.
- **Install Python 3.12 side-by-side inside a Python 3.11 PyTorch base**:
  duplicates the runtime and forces reinstalling the entire CUDA/PyTorch stack
  on top of an unused base environment. Rejected in favor of the first-party
  PyTorch 2.10.0 Python 3.12 image.
- **Bake third-party custom nodes directly into the public Docker image**:
  couples image rebuilds to plugin releases and introduces third-party code
  into a public image. Rejected; custom nodes stay on the managed mount
  configured in `config/extra_model_paths.yaml`.
- **Disable Docker builds on pull requests**: avoids WIF errors but loses
  pre-merge validation of Dockerfile changes. Rejected in favor of build-only
  validation (`push=false`) with an automated CPU startup smoke test.

## Consequences

- Both Dockerfiles produce deterministic Python 3.12 + PyTorch 2.10.0+cu128 +
  ComfyUI `v0.11.1` images with verified build-time imports.
- Pull requests (including dependency updates) build and smoke-test both
  Dockerfiles on GitHub-hosted Linux runners without requiring GCP publish
  credentials or pushing unmerged images to Artifact Registry.
- Branch and release publication keeps the existing WIF authentication,
  permissions, and public Artifact Registry target unchanged, with sanitized
  tags and artifact names.
- GPU inference and real model execution remain outside CI and must be verified
  separately during controlled service rollout.

## Verification

- `tests/test_image_contract.py` verifies both Dockerfiles, `constraints-cu128.txt`,
  `config/extra_model_paths.yaml`, workflow build-only separation, signed-tag
  release gates, immutable tag overwrite prevention, digest recording,
  SHA-pinned actions across all three workflows, and smoke script syntax.
- `tools/inpaint-run/tests` continues to run in `contract-tests`.
- Pull-request CI executes `docker/build-push-action` (`push: false`,
  `load: true`) for both Dockerfiles followed by
  `scripts/verify_image_smoke.py` verifying Python 3.12+, PyTorch 2.10.0+cu128,
  ComfyUI `v0.11.1`, `/system_stats` HTTP 200, and mounted custom-node route
  registration under `/data/config/comfy/custom_nodes`.
