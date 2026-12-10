"""Local correctness check for FlashInfer-Bench's Qwen3 paged GQA decode shape."""

from __future__ import annotations

import json
import math
from itertools import pairwise

import torch
from torch.nn.functional import scaled_dot_product_attention

DEFINITION = "gqa_paged_decode_h32_kv4_d128_ps1"
QUERY_HEADS = 32
KV_HEADS = 4
HEAD_DIM = 128
GROUP_SIZE = QUERY_HEADS // KV_HEADS
PAGE_TILE = 32
SCALE = HEAD_DIM ** -0.5
SEED = 4128
OUTPUT_TOLERANCE = {"atol": 1e-3, "rtol": 1e-2}
LSE_TOLERANCE = {"atol": 2e-5, "rtol": 2e-5}

Inputs = tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, float]


def paged_decode(
    q: torch.Tensor, k_cache: torch.Tensor, v_cache: torch.Tensor,
    kv_indptr: torch.Tensor, kv_indices: torch.Tensor, sm_scale: float,
) -> tuple[torch.Tensor, torch.Tensor]:
    output = torch.zeros_like(q)
    lse = q.new_full(q.shape[:-1], -math.inf, dtype=torch.float32)
    for row, (start, stop) in enumerate(pairwise(kv_indptr.tolist())):
        if start == stop:
            continue
        query = q[row].float().reshape(KV_HEADS, GROUP_SIZE, HEAD_DIM)
        peak = query.new_full(query.shape[:-1], -math.inf)
        mass = torch.zeros_like(peak)
        weighted = torch.zeros_like(query)
        for offset in range(start, stop, PAGE_TILE):
            ids = kv_indices[offset:min(offset + PAGE_TILE, stop)].long()
            keys = k_cache[ids, 0].float().transpose(0, 1)
            values = v_cache[ids, 0].float().transpose(0, 1)
            logits = (query @ keys.transpose(-1, -2)) * sm_scale
            next_peak = torch.maximum(peak, logits.amax(dim=-1))
            # Rescale the preceding tiles to the new softmax maximum.
            rescale = torch.exp(peak - next_peak)
            weights = torch.exp(logits - next_peak.unsqueeze(-1))
            mass = mass * rescale + weights.sum(dim=-1)
            weighted = weighted * rescale.unsqueeze(-1) + weights @ values
            peak = next_peak
        output[row] = (weighted / mass.unsqueeze(-1)).reshape_as(q[row])
        lse[row] = ((peak + mass.log()) / math.log(2.0)).reshape(-1)
    return output, lse


def dense_oracle(
    q: torch.Tensor, k_cache: torch.Tensor, v_cache: torch.Tensor,
    kv_indptr: torch.Tensor, kv_indices: torch.Tensor, sm_scale: float,
) -> tuple[torch.Tensor, torch.Tensor]:
    output = torch.zeros_like(q)
    lse = q.new_full(q.shape[:-1], -math.inf, dtype=torch.float32)
    for row in range(len(q)):
        pages = kv_indices[kv_indptr[row]:kv_indptr[row + 1]]
        if pages.numel() == 0:
            continue
        keys = k_cache.index_select(0, pages)[:, 0].movedim(1, 0).double()
        values = v_cache.index_select(0, pages)[:, 0].movedim(1, 0).double()
        keys = keys.repeat_interleave(GROUP_SIZE, dim=0)
        values = values.repeat_interleave(GROUP_SIZE, dim=0)
        query = q[row].double()
        output[row] = scaled_dot_product_attention(
            query.unsqueeze(1), keys, values, scale=sm_scale,
        ).squeeze(1)
        scores = torch.einsum("hd,htd->ht", query, keys) * sm_scale
        lse[row] = torch.logsumexp(scores, dim=-1) / math.log(2.0)
    return output, lse


def make_inputs(
    generator: torch.Generator, page_count: int, lengths: tuple[int, ...],
    *, logit_scale: float = 1.0,
) -> Inputs:
    q = (torch.randn(
        len(lengths), QUERY_HEADS, HEAD_DIM, generator=generator,
    ) * logit_scale).bfloat16()
    # Stride the feature axis to exercise noncontiguous page storage.
    cache_shape = (page_count, 1, KV_HEADS, HEAD_DIM * 2)
    keys = torch.randn(cache_shape, generator=generator).bfloat16()[..., ::2]
    values = torch.randn(cache_shape, generator=generator).bfloat16()[..., ::2]
    offsets = [0]
    for length in lengths:
        offsets.append(offsets[-1] + length)
    indices = [torch.randperm(page_count, generator=generator)[:length] for length in lengths]
    return q, keys, values, torch.tensor(offsets, dtype=torch.int32), torch.cat(indices).int(), SCALE


def check_case(name: str, inputs: Inputs) -> dict[str, int | float]:
    actual_output, actual_lse = paged_decode(*inputs)
    expected_output, expected_lse = dense_oracle(*inputs)
    torch.testing.assert_close(
        actual_output, expected_output, msg=lambda error: f"{name}: output\n{error}", **OUTPUT_TOLERANCE,
    )
    torch.testing.assert_close(
        actual_lse, expected_lse, msg=lambda error: f"{name}: base-2 LSE\n{error}", **LSE_TOLERANCE,
    )
    valid = torch.isfinite(expected_lse)
    return {
        "queries": len(inputs[0]),
        "page_indices": inputs[4].numel(),
        "max_output_error": (actual_output.float() - expected_output.float()).abs().max().item(),
        "max_lse_error": (actual_lse[valid] - expected_lse[valid]).abs().max().item() if valid.any() else 0.0,
    }


def check_known_values() -> None:
    queries = torch.zeros(2, QUERY_HEADS, HEAD_DIM, dtype=torch.bfloat16)
    keys = torch.zeros(2, 1, KV_HEADS, HEAD_DIM, dtype=torch.bfloat16)
    values = keys.clone()
    values[1, 0] = torch.arange(1, 5).reshape(4, 1)
    offsets = torch.tensor([0, 0, 1], dtype=torch.int32)
    pages = torch.tensor([1], dtype=torch.int32)
    output, lse = paged_decode(queries, keys, values, offsets, pages, SCALE)
    expected = torch.tensor([1.0] * 8 + [2.0] * 8 + [3.0] * 8 + [4.0] * 8, dtype=torch.bfloat16)
    torch.testing.assert_close(output[0], torch.zeros_like(output[0]), rtol=0, atol=0)
    torch.testing.assert_close(output[1], expected[:, None].expand(32, 128), rtol=0, atol=0)
    torch.testing.assert_close(lse[0], torch.full_like(lse[0], -math.inf), rtol=0, atol=0)
    torch.testing.assert_close(lse[1], torch.zeros_like(lse[1]), rtol=0, atol=0)


@torch.inference_mode()
def main() -> None:
    torch.set_num_threads(1)
    generator = torch.Generator(device="cpu").manual_seed(SEED)
    check_known_values()
    workloads = {
        "published_axes": make_inputs(generator, 8, (7,)),
        "ragged_tile_boundaries": make_inputs(generator, 96, (0, 1, 32, 33, 67)),
        "large_logits": make_inputs(generator, 80, (65,), logit_scale=128.0),
        "empty_cache": make_inputs(generator, 0, (0, 0)),
    }
    results = {name: check_case(name, inputs) for name, inputs in workloads.items()}
    print(json.dumps({
        "ok": True,
        "definition": DEFINITION,
        "device": "cpu",
        "torch_version": torch.__version__,
        "seed": SEED,
        "known_values_passed": True,
        "workloads": results,
        "tolerances": {"output": OUTPUT_TOLERANCE, "lse": LSE_TOLERANCE},
    }, sort_keys=True))


if __name__ == "__main__":
    main()
