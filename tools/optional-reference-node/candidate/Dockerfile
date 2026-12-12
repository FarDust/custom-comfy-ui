# This image is built explicitly from a verified assembly context for App Mode qualification.
ARG COMFYUI_CARRIER
FROM ${COMFYUI_CARRIER}

ARG COMFYUI_CARRIER
ARG FRONTEND_MANIFEST_SHA256
LABEL io.fardust.comfyui.candidate="optional-reference-app-mode" \
      io.fardust.comfyui.carrier="${COMFYUI_CARRIER}" \
      io.fardust.comfyui.frontend-base="bbd4f88a9dd8e0f91d7b027d3f44b578b170e560" \
      io.fardust.comfyui.frontend-tree="87f441fac51ef8520e7231b0701d43713f6a083e" \
      io.fardust.comfyui.frontend-manifest-sha256="${FRONTEND_MANIFEST_SHA256}"

COPY frontend/ /opt/comfy-app-mode/
COPY nodes/optional_reference.py /stable-diffusion/custom_nodes/fardust_optional_reference_image/__init__.py
COPY nodes/protected_mask.py /stable-diffusion/custom_nodes/fardust_protected_mask/__init__.py

RUN --network=none \
    printf '%s\n' "$COMFYUI_CARRIER" | grep -Eq '^[^[:space:]]+@sha256:[0-9a-f]{64}$' && \
    test "$(git -C /stable-diffusion rev-parse HEAD)" = 96489a738aa2b10cf8505d63348543d5d9e0595a && \
    cd /opt/comfy-app-mode && \
    test -f site/index.html && test -d site/assets && \
    test -s COPYING && test -s provenance.json && \
    test -z "$(find . ! -type f ! -type d -print -quit)" && \
    test "${#FRONTEND_MANIFEST_SHA256}" -eq 64 && \
    printf '%s  SHA256SUMS\n' "$FRONTEND_MANIFEST_SHA256" | sha256sum --check --strict - && \
    printf '%s  COPYING\n' 3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986 | sha256sum --check --strict - && \
    find . -type f ! -path './SHA256SUMS' -print0 | LC_ALL=C sort -z | \
      xargs -0 sha256sum > /tmp/comfy-app-mode-sha256 && \
    cmp SHA256SUMS /tmp/comfy-app-mode-sha256 && \
    rm /tmp/comfy-app-mode-sha256 && \
    printf '%s  %s\n' \
      cf55c0a0b25f69c3f32b559a2e7b29616214e99c7f31ffd24edb929d9dcf741c /stable-diffusion/custom_nodes/fardust_optional_reference_image/__init__.py \
      da6204787c0144334d2f68c8ba41507f6f20799077fdc84cbef386abad1a00e9 /stable-diffusion/custom_nodes/fardust_protected_mask/__init__.py | \
      sha256sum --check --strict -

ENTRYPOINT ["python", "-u", "main.py", "--listen", "--port", "7860", "--enable-manager", "--front-end-root", "/opt/comfy-app-mode/site"]
