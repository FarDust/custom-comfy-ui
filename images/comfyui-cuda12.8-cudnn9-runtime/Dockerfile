# Build the opt-in gallery extension without adding Node.js to the ComfyUI runtime.
FROM node:24.23.0-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS output-gallery-web
WORKDIR /build/output-gallery/frontend
COPY tools/output-gallery/frontend/package.json tools/output-gallery/frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY tools/output-gallery/frontend/tsconfig.json tools/output-gallery/frontend/vite.config.ts ./
COPY tools/output-gallery/frontend/src ./src
RUN npm run build

FROM scratch AS output-gallery-assets
COPY --from=output-gallery-web /build/output-gallery/comfy_extension/web/ /

# Pinned Python 3.12 + PyTorch 2.10.0 CUDA 12.8 / cuDNN 9 base; as decided in docs/adr/comfyui_python312_cuda128_image_adr.md
FROM pytorch/pytorch:2.10.0-cuda12.8-cudnn9-runtime@sha256:b85566342b86d13a67712e9315d40cdc2dad7f8d86df1aff3831f80835edbcca AS stock

ARG COMFYUI_TAG=v0.48.0
ARG COMFYUI_COMMIT=96489a738aa2b10cf8505d63348543d5d9e0595a

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_PREFER_BINARY=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    ROOT=/stable-diffusion

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    libgl1 \
    libglib2.0-0 \
    build-essential \
    cmake \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Provide libcuda.so linker script pointing to host-injected libcuda.so.1 for native extensions.
RUN mkdir -p /usr/local/lib && \
    printf "/* GNU ld script */\nGROUP ( libcuda.so.1 )\n" > /usr/local/lib/libcuda.so

ENV LIBRARY_PATH="/usr/local/lib" \
    PATH="/root/.local/bin:${PATH}"

COPY --from=ghcr.io/astral-sh/uv:0.12.5@sha256:e85be844203885286c60ffad8a858d48afb6c5a5c237ca0e67f12e74b8f174b1 /uv /uvx /usr/local/bin/

COPY config/constraints-cu128.txt config/requirements-mounted-manager.txt /tmp/
COPY config/requirements-wan-video-wrapper.txt /tmp/

RUN --mount=type=bind,source=tools/output-gallery,target=/tmp/output-gallery \
    --mount=type=cache,target=/root/.cache/uv \
    uv export --project /tmp/output-gallery --locked --no-dev --no-emit-project --no-hashes \
      --output-file /tmp/output-gallery-constraints.txt && \
    uv pip install --system --break-system-packages --python "$(command -v python)" \
      -c /tmp/constraints-cu128.txt comfy-cli && \
    git clone --depth 1 --branch "${COMFYUI_TAG}" https://github.com/Comfy-Org/ComfyUI.git "${ROOT}" && \
    test "$(git -C "${ROOT}" rev-parse HEAD)" = "${COMFYUI_COMMIT}" && \
    uv pip install --system --break-system-packages --python "$(command -v python)" \
      --extra-index-url https://download.pytorch.org/whl/cu128 \
      --index-strategy unsafe-best-match \
      -c /tmp/output-gallery-constraints.txt \
      -c /tmp/constraints-cu128.txt \
      -r "${ROOT}/requirements.txt" \
      -r "${ROOT}/manager_requirements.txt" \
      -r /tmp/requirements-mounted-manager.txt \
      -r /tmp/requirements-wan-video-wrapper.txt \
      av pyhocon sageattention diffusers bitsandbytes \
      omegaconf opencv-python-headless markdownify==1.2.4 \
      plyfile ftfy scikit-image trimesh /tmp/output-gallery && \
    rm -f /tmp/constraints-cu128.txt /tmp/requirements-mounted-manager.txt /tmp/requirements-wan-video-wrapper.txt /tmp/output-gallery-constraints.txt

# Bound signature allocations during subgraph expansion; see docs/adr/comfyui_gallery_cache_adr.md.
RUN --mount=type=bind,source=images/patches/comfyui-v0.48.0,target=/tmp/comfy-cache-patch \
    cd "${ROOT}" && \
    sha256sum -c /tmp/comfy-cache-patch/before.sha256 && \
    git apply --check /tmp/comfy-cache-patch/cache-signature-fragments.patch /tmp/comfy-cache-patch/origin-middleware-dns.patch && \
    git apply /tmp/comfy-cache-patch/cache-signature-fragments.patch /tmp/comfy-cache-patch/origin-middleware-dns.patch && \
    sha256sum -c /tmp/comfy-cache-patch/after.sha256 && \
    PYTHONPATH="${ROOT}" python /tmp/comfy-cache-patch/verify_cache_signature.py --cpu && \
    python /tmp/comfy-cache-patch/verify_origin_middleware.py "${ROOT}/server.py"

WORKDIR ${ROOT}

RUN comfy --skip-prompt tracking disable

RUN python -c "\
from importlib.metadata import version; \
import sys, aiohttp, av, bitsandbytes, cv2, diffusers, ftfy, omegaconf, plyfile, pyhocon, sageattention, skimage, torch, torchaudio, torchvision, trimesh; \
assert sys.version_info >= (3, 12), f'Python >=3.12 required, got {sys.version}'; \
assert torch.__version__ == '2.10.0+cu128', f'Unexpected torch: {torch.__version__}'; \
assert torchvision.__version__ == '0.25.0+cu128', f'Unexpected torchvision: {torchvision.__version__}'; \
assert torchaudio.__version__ == '2.10.0+cu128', f'Unexpected torchaudio: {torchaudio.__version__}'; \
assert torch.version.cuda == '12.8', f'Unexpected CUDA: {torch.version.cuda}'; \
assert version('comfyui-manager') == '4.6', 'Unexpected ComfyUI Manager'; \
assert version('comfyui-frontend-package') == '1.61.13', 'Unexpected ComfyUI Frontend'; \
assert version('comfy-aimdo') == '0.6.2', 'Unexpected Comfy AIMDO'; \
assert version('comfy-kitchen') == '0.2.43', 'Unexpected Comfy Kitchen'; \
print('Verified runtime:', sys.version.split()[0], torch.__version__, torchvision.__version__, torchaudio.__version__, 'aiohttp', aiohttp.__version__)"

COPY config/extra_model_paths.yaml ${ROOT}/extra_model_paths.yaml
COPY tools/output-gallery/comfy_extension/__init__.py ${ROOT}/custom_nodes/comfy_output_gallery/__init__.py
COPY --from=output-gallery-assets / ${ROOT}/custom_nodes/comfy_output_gallery/web/

ENV COMFY_OUTPUT_GALLERY_ENABLED=false \
    NVIDIA_VISIBLE_DEVICES=all \
    PYTHONPATH="${ROOT}" \
    CLI_ARGS=""

ENTRYPOINT ["python", "-u", "main.py", "--listen", "--port", "7860", "--enable-manager"]

# The named local build context replaces this empty stage in canonical CI.
FROM scratch AS app-mode-packet
FROM stock AS app-mode-enabled

COPY tools/private-region-worker/src/comfy_private_region_worker/ ${ROOT}/custom_nodes/fardust_private_region_worker/
ENV COMFYUI_APP_MODE_ENABLED=false
ARG FRONTEND_MANIFEST_SHA256
LABEL io.fardust.comfyui.frontend-base="bbd4f88a9dd8e0f91d7b027d3f44b578b170e560" \
      io.fardust.comfyui.frontend-tree="a727f9642c9eaab007d58b4f82955d958a92c223" \
      io.fardust.comfyui.frontend-manifest-sha256="$FRONTEND_MANIFEST_SHA256"

COPY --from=app-mode-packet /frontend/ /opt/comfy-app-mode/
COPY --from=app-mode-packet /nodes/optional_reference.py /opt/comfy-app-mode/custom_nodes/fardust_optional_reference_image/__init__.py
COPY --from=app-mode-packet /nodes/protected_mask.py /opt/comfy-app-mode/custom_nodes/fardust_protected_mask/__init__.py
COPY images/app-mode/extra_model_paths.yaml /opt/comfy-app-mode/extra_model_paths.yaml
COPY images/app-mode/launch.py /opt/comfy-app-mode/launch.py
RUN --network=none --mount=type=bind,source=images/app-mode/verify_packet.py,target=/tmp/verify_app_mode_packet.py \
    test "$(git -C /stable-diffusion rev-parse HEAD)" = 96489a738aa2b10cf8505d63348543d5d9e0595a && \
    python /tmp/verify_app_mode_packet.py /opt/comfy-app-mode "$FRONTEND_MANIFEST_SHA256"

ENTRYPOINT ["python", "-u", "/opt/comfy-app-mode/launch.py"]

# Direct builds include the same dark private worker extension.
FROM stock AS standard
COPY tools/private-region-worker/src/comfy_private_region_worker/ ${ROOT}/custom_nodes/fardust_private_region_worker/
