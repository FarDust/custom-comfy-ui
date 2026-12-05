# Pinned Python 3.12 + PyTorch 2.10.0 CUDA 12.8 / cuDNN 9 base; as decided in docs/adr/comfyui_python312_cuda128_image_adr.md
FROM pytorch/pytorch:2.10.0-cuda12.8-cudnn9-runtime@sha256:b85566342b86d13a67712e9315d40cdc2dad7f8d86df1aff3831f80835edbcca

ARG COMFYUI_TAG=v0.47.0
ARG COMFYUI_COMMIT=4ff9e8438fef74e5953a852e9ce22b738f0c837a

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

RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system --break-system-packages --python "$(command -v python)" \
      -c /tmp/constraints-cu128.txt comfy-cli && \
    git clone --depth 1 --branch "${COMFYUI_TAG}" https://github.com/Comfy-Org/ComfyUI.git "${ROOT}" && \
    test "$(git -C "${ROOT}" rev-parse HEAD)" = "${COMFYUI_COMMIT}" && \
    uv pip install --system --break-system-packages --python "$(command -v python)" \
      --extra-index-url https://download.pytorch.org/whl/cu128 \
      --index-strategy unsafe-best-match \
      -c /tmp/constraints-cu128.txt \
      -r "${ROOT}/requirements.txt" \
      -r "${ROOT}/manager_requirements.txt" \
      -r /tmp/requirements-mounted-manager.txt \
      -r /tmp/requirements-wan-video-wrapper.txt \
      av pyhocon sageattention diffusers bitsandbytes \
      omegaconf opencv-python-headless \
      plyfile ftfy scikit-image trimesh && \
    rm -f /tmp/constraints-cu128.txt /tmp/requirements-mounted-manager.txt /tmp/requirements-wan-video-wrapper.txt

# Bound signature allocations during subgraph expansion; see docs/adr/comfyui_gallery_cache_adr.md.
RUN --mount=type=bind,source=images/patches/comfyui-v0.47.0,target=/tmp/comfy-cache-patch \
    cd "${ROOT}" && \
    sha256sum -c /tmp/comfy-cache-patch/before.sha256 && \
    git apply --check /tmp/comfy-cache-patch/cache-signature-fragments.patch /tmp/comfy-cache-patch/origin-middleware-dns.patch && \
    git apply /tmp/comfy-cache-patch/cache-signature-fragments.patch /tmp/comfy-cache-patch/origin-middleware-dns.patch && \
    sha256sum -c /tmp/comfy-cache-patch/after.sha256 && \
    PYTHONPATH="${ROOT}" python /tmp/comfy-cache-patch/verify_cache_signature.py --cpu && \
    python /tmp/comfy-cache-patch/verify_origin_middleware.py "${ROOT}/server.py"

WORKDIR ${ROOT}

RUN comfy --skip-prompt node registry-install comfyui-model-manager && \
    comfy --skip-prompt tracking disable

RUN python -c "\
import pathlib, sys, aiohttp, av, bitsandbytes, cv2, diffusers, ftfy, omegaconf, plyfile, pyhocon, sageattention, skimage, torch, torchaudio, torchvision, trimesh; \
assert sys.version_info >= (3, 12), f'Python >=3.12 required, got {sys.version}'; \
assert torch.__version__ == '2.10.0+cu128', f'Unexpected torch: {torch.__version__}'; \
assert torchvision.__version__ == '0.25.0+cu128', f'Unexpected torchvision: {torchvision.__version__}'; \
assert torchaudio.__version__ == '2.10.0+cu128', f'Unexpected torchaudio: {torchaudio.__version__}'; \
assert torch.version.cuda == '12.8', f'Unexpected CUDA: {torch.version.cuda}'; \
nodes = list(pathlib.Path('/stable-diffusion/custom_nodes').iterdir()); \
assert any('model-manager' in p.name.lower() or 'model_manager' in p.name.lower() for p in nodes), f'comfyui-model-manager missing from {nodes}'; \
print('Verified runtime:', sys.version.split()[0], torch.__version__, torchvision.__version__, torchaudio.__version__, 'aiohttp', aiohttp.__version__)"

COPY config/extra_model_paths.yaml ${ROOT}/extra_model_paths.yaml

ENV NVIDIA_VISIBLE_DEVICES=all \
    PYTHONPATH="${ROOT}" \
    CLI_ARGS=""

ENTRYPOINT ["python", "-u", "main.py", "--listen", "--port", "7860", "--enable-manager"]
