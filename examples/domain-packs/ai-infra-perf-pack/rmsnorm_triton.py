"""Verify a fused Triton implementation of KernelBench level 1 case 36."""

import argparse
import hashlib
import json

import torch
import triton
import triton.language as tl
from rmsnorm_cpu import (
    EPSILON,
    SEED,
    SHAPE,
    SOURCE_REVISION,
    assert_matches,
    next_batch,
    reference,
)
from triton.backends.compiler import GPUTarget
from triton.compiler import ASTSource

PIXEL_TILE = 64


@triton.jit
def rmsnorm_kernel(source, output, pixels: tl.constexpr, tile: tl.constexpr, epsilon: tl.constexpr):
    pixel = tl.program_id(0) * tile + tl.arange(0, tile)
    feature = tl.arange(0, 64)
    batch_offset = tl.program_id(1) * 64 * pixels
    offset = batch_offset + feature[:, None] * pixels + pixel[None, :]
    valid = pixel[None, :] < pixels
    value = tl.load(source + offset, valid, other=0.0)
    inverse_rms = tl.rsqrt(tl.sum(value * value, axis=0) / 64.0 + epsilon)
    tl.store(output + offset, value * inverse_rms[None, :], valid)


def candidate(value: torch.Tensor) -> torch.Tensor:
    value = value.contiguous()
    pixels = value.shape[2] * value.shape[3]
    result = torch.empty_like(value)
    rmsnorm_kernel[(triton.cdiv(pixels, PIXEL_TILE), value.shape[0])](
        value, result, pixels, PIXEL_TILE, EPSILON, num_warps=4,
    )
    return result


def compile_sm80() -> dict[str, str | int]:
    pixels = SHAPE[2] * SHAPE[3]
    source = ASTSource(
        rmsnorm_kernel,
        signature={
            "source": "*fp32", "output": "*fp32", "pixels": "constexpr", "tile": "constexpr", "epsilon": "constexpr",
        },
        constexprs={"pixels": pixels, "tile": PIXEL_TILE, "epsilon": EPSILON},
    )
    program = triton.compile(source, target=GPUTarget("cuda", 80, 32), options={"num_warps": 4})
    cubin = program.asm["cubin"]
    if not cubin.startswith(b"\x7fELF"):
        raise RuntimeError("Expected a CUDA ELF kernel image.")
    return {"target": "sm80", "cubin_bytes": len(cubin), "cubin_sha256": hashlib.sha256(cubin).hexdigest()}


def verify(device: str, batches: int) -> dict[str, object]:
    probe = torch.zeros((2, SHAPE[1], 3, 5), dtype=torch.float32)
    probe[0, 0, 0, 0] = 1e-7
    probe[1, 0, 2, 4] = -2.0
    probe[1, 1, 2, 4] = 1.0
    edge_cases = (torch.zeros_like(probe), probe, probe.transpose(2, 3))
    for value in edge_cases:
        assert_matches(candidate(value.to(device)), reference(value))

    generator = torch.Generator(device="cpu").manual_seed(SEED)
    max_error = 0.0
    for _ in range(batches):
        value = next_batch(generator)
        actual = candidate(value.to(device)).cpu()
        expected = reference(value)
        assert_matches(actual, expected)
        max_error = max(max_error, (actual - expected).abs().max().item())
    return {
        "device": device,
        "oracle_device": "cpu",
        "checked_shape": [batches, *SHAPE[1:]],
        "edge_cases": len(edge_cases),
        "max_absolute_error": max_error,
    }


@torch.inference_mode()
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("interpret", "compile-sm80", "cuda"))
    mode = parser.parse_args().mode
    if (mode == "interpret") != triton.knobs.runtime.interpret:
        parser.error("set TRITON_INTERPRET=1 for interpret mode and unset it for compile or cuda mode")
    if mode == "cuda" and not torch.cuda.is_available():
        parser.error("cuda mode requires a CUDA-enabled PyTorch installation and device")

    torch.set_num_threads(1)
    if mode == "compile-sm80":
        result = compile_sm80()
    elif mode == "interpret":
        result = verify("cpu", 1)
    else:
        result = verify("cuda", SHAPE[0])
    print(json.dumps({
        "ok": True, "mode": mode, "triton_version": triton.__version__,
        "torch_version": torch.__version__, "source_revision": SOURCE_REVISION, **result,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
