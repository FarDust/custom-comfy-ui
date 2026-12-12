"""Compare installed signature semantics against the image's pinned upstream source."""
from __future__ import annotations

import asyncio
import subprocess
from types import ModuleType

import comfy.options

comfy.options.enable_args_parsing()

from comfy_execution import caching
from comfy_execution.cache_provider import _contains_self_unequal, _serialize_cache_key
from comfy_execution.graph import DynamicPrompt
from execution import IsChangedCache


def upstream_caching() -> ModuleType:
    source = subprocess.check_output(["git", "show", "HEAD:comfy_execution/caching.py"])
    module = ModuleType("comfy_cache_upstream")
    exec(compile(source, "upstream/comfy_execution/caching.py", "exec"), module.__dict__)
    return module


def node(**inputs):
    return {"class_type": "CLIPTextEncode", "inputs": inputs}


async def signatures(module, prompt, *, mutate=False):
    class MutatingSignature(module.CacheKeySetInputSignature):
        def __init__(self, *args):
            super().__init__(*args)
            self.earlier = None

        async def get_immediate_node_signature(self, dynprompt, node_id, order_mapping):
            fragment = await super().get_immediate_node_signature(dynprompt, node_id, order_mapping)
            if node_id == "dependent":
                self.earlier = fragment
            elif node_id == "source" and self.earlier is not None:
                self.earlier.append(("later-callback", 3))
            return fragment

    key_type = MutatingSignature if mutate else module.CacheKeySetInputSignature
    cache = module.LRUCache(key_type)
    changes = IsChangedCache("cache-parity", prompt, cache)
    node_ids = ["dependent"] if mutate else list(prompt.original_prompt)
    await cache.set_prompt(prompt, node_ids, changes)
    return cache.cache_key_set.keys


async def verify() -> None:
    base = upstream_caching()
    prompt = DynamicPrompt({
        "source": node(text="example"),
        "dependent": node(clip=["source", 0]),
        "integer": node(value=1),
        "float": node(value=1.0),
        "truth": node(value=True),
        "negative_zero": node(value=-0.0),
        "positive_zero": node(value=0.0),
        "nested": node(value={"values": [2, "example"], "enabled": False}),
        "long_text": node(value="example" * 1024),
        "large_integer": node(value=2**100),
        "nested_tuple": node(value=((((-0.0,),),),)),
        "nan": node(value=float("nan")),
        "opaque": node(value=object()),
        "linked_opaque": node(clip=["opaque", 0]),
    })
    before = await signatures(base, prompt)
    after = await signatures(caching, prompt)
    if list(before) != list(after):
        raise RuntimeError("Cache signature node order changed")
    for name, original in before.items():
        candidate = after[name]
        excluded = name in {"nan", "opaque", "linked_opaque"}
        # Each version has its own Unhashable class. Self-inequality is the
        # provider's contract and is independent of the defining module.
        if _contains_self_unequal(original) != excluded or _contains_self_unequal(candidate) != excluded:
            raise RuntimeError(f"External cache eligibility changed for {name}")
        if not excluded and (original != candidate or _serialize_cache_key(original) != _serialize_cache_key(candidate)):
            raise RuntimeError(f"Cache identity changed for {name}")
    if await signatures(base, prompt, mutate=True) != await signatures(caching, prompt, mutate=True):
        raise RuntimeError("Cache signature now freezes before later callbacks complete")
    print(f"Verified {len(before)} cache signatures and callback ordering")


if __name__ == "__main__":
    asyncio.run(verify())
