# Keep ComfyUI responsive during cache signature calculation

## Context

Expanded graphs can calculate hundreds of cache keys in one worker thread. Rebuilding the same immutable parts repeatedly creates large numbers of tracked Python objects. Garbage collection during expansion can delay the HTTP loop even when a gallery request takes less than a millisecond to handle.

## Decision

Both image variants apply the same versioned patch to the pinned ComfyUI 0.48.0 source. The original patch shipped with 0.47.0. The 0.48.0 rebase keeps its signature behavior and includes the new upstream import context. The build checks the file digest before and after applying the patch and verifies cache behavior on CPU. When updating the upstream pin, re-evaluate whether the patch still applies or is needed.

The patch reuses immutable parts of cache signatures within one key-building batch. It caps the temporary index and uses the upstream conversion for values outside those limits. It preserves signature shape, provider hashes, input change callbacks and the normal Python garbage collector. The index releases its references when the batch finishes.

## Alternatives

- Reusing all keys from subcaches shortened key calculation in isolation. It did not consistently improve HTTP tail latency.
- Deferring garbage collection isolated the cause in a disposable experiment. Applying that policy to a running image would change memory behavior beyond the cache.
- Caching gallery responses would leave the same event loop stalls on other routes and could serve stale job state.

## Consequences and verification

The CPU build test compares local identity and external provider hashes to the pinned upstream Git blob. It includes nested values, distinct numeric encodings, non-cacheable values, dependency links, and values that change during signature callbacks. Deployment acceptance also requires measuring gallery and control routes during graph expansion and verifying real output retrieval on the published image.
