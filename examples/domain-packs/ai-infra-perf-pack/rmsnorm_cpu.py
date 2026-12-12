"""Verify KernelBench level 1 case 36 on CPU or Apple MPS."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import time
from collections.abc import Callable

import torch
from torch.nn import functional
from torch.profiler import ProfilerActivity, profile

SOURCE_REVISION = "423217d9fda91e0c2d67e4a43bf62f96f6d104f1"
SOURCE_PATH = "KernelBench/level1/36_RMSNorm_.py"
SHAPE = (112, 64, 512, 512)
EPSILON = 1e-5
RTOL = 2e-6
ATOL = 1e-6
SEED = 36

Operator = Callable[[torch.Tensor], torch.Tensor]


def rms_norm(value: torch.Tensor) -> torch.Tensor:
    inverse_rms = torch.rsqrt(value.square().mean(dim=1, keepdim=True) + EPSILON)
    return value * inverse_rms


def reference(value: torch.Tensor) -> torch.Tensor:
    features_last = value.movedim(1, -1)
    result = functional.rms_norm(features_last, (value.shape[1],), eps=EPSILON)
    return result.movedim(-1, 1)


def assert_matches(actual: torch.Tensor, expected: torch.Tensor) -> None:
    torch.testing.assert_close(actual.cpu(), expected, rtol=RTOL, atol=ATOL)


def check_edge_cases(device: str) -> int:
    probe = torch.zeros((2, SHAPE[1], 3, 5), dtype=torch.float32)
    probe[0, 0, 0, 0] = 2
    probe[0, 1, 0, 0] = -1
    probe[1, 0, 0, 0] = 1e-7
    literal = 2 / math.sqrt(5 / SHAPE[1] + EPSILON)
    torch.testing.assert_close(rms_norm(probe.to(device))[0, 0, 0, 0].item(), literal, rtol=RTOL, atol=ATOL)

    cases = (
        torch.zeros_like(probe),
        probe,
        probe.transpose(2, 3),
    )
    for value in cases:
        assert_matches(rms_norm(value.to(device)), reference(value))
    return len(cases)


def replay_full_shape(generator: torch.Generator, device: str) -> float:
    max_error = 0.0
    for _ in range(SHAPE[0]):
        value = next_batch(generator)
        expected = reference(value)
        actual = rms_norm(value.to(device)).cpu()
        assert_matches(actual, expected)
        max_error = max(max_error, (actual - expected).abs().max().item())
    return max_error


def next_batch(generator: torch.Generator) -> torch.Tensor:
    return torch.rand((1, *SHAPE[1:]), generator=generator, dtype=torch.float32, device="cpu")


def synchronize(value: torch.Tensor) -> None:
    if value.device.type == "mps":
        torch.mps.synchronize()


def paired_replay(value: torch.Tensor, expected: torch.Tensor) -> list[dict[str, int | str]]:
    # Equal warmup and the same retained input for every measured arm.
    assert_matches(reference(value), expected)
    assert_matches(rms_norm(value), expected)
    arms: tuple[tuple[str, Operator], ...] = (
        ("reference", reference), ("candidate", rms_norm),
        ("candidate", rms_norm), ("reference", reference),
    )
    rows: list[dict[str, int | str]] = []
    for name, operation in arms:
        synchronize(value)
        start = time.perf_counter_ns()
        actual = operation(value)
        synchronize(value)
        elapsed = time.perf_counter_ns() - start
        assert_matches(actual, expected)
        rows.append({"arm": name, "elapsed_ns": elapsed})
    return rows


def profile_cpu(value: torch.Tensor, expected: torch.Tensor) -> list[dict[str, int | float | str]]:
    with profile(activities=[ProfilerActivity.CPU]) as profiler:
        actual = rms_norm(value)
        synchronize(value)
    assert_matches(actual, expected)
    operators = sorted(
        (op for op in profiler.key_averages() if op.key.startswith("aten::")),
        key=lambda op: (-op.self_cpu_time_total, op.key),
    )
    return [
        {"operator": op.key, "calls": op.count, "self_cpu_us": round(op.self_cpu_time_total, 3)}
        for op in operators[:5]
    ]


@torch.inference_mode()
def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=("cpu", "mps"), default="cpu")
    device = parser.parse_args().device
    if device == "mps":
        if not torch.backends.mps.is_available():
            parser.error("this PyTorch installation or Mac does not provide an MPS device")
        if os.environ.get("PYTORCH_ENABLE_MPS_FALLBACK") not in (None, "0"):
            parser.error("unset PYTORCH_ENABLE_MPS_FALLBACK or set it to 0 to verify MPS execution")

    torch.set_num_threads(1)
    generator = torch.Generator(device="cpu").manual_seed(SEED)
    edge_case_count = check_edge_cases(device)
    max_error = replay_full_shape(generator, device)
    representative = next_batch(torch.Generator(device="cpu").manual_seed(SEED))
    expected = reference(representative)
    representative = representative.to(device)
    paired = paired_replay(representative, expected)
    operations = profile_cpu(representative, expected)
    if not operations:
        raise RuntimeError("Expected PyTorch CPU operator profiler events.")

    print(json.dumps({
        "ok": True,
        "source_revision": SOURCE_REVISION,
        "source_path": SOURCE_PATH,
        "platform": platform.system(),
        "architecture": platform.machine(),
        "torch_version": torch.__version__,
        "device": representative.device.type,
        "oracle_device": expected.device.type,
        "threads": torch.get_num_threads(),
        "dtype": "float32",
        "seed": SEED,
        "shape": SHAPE,
        "epsilon": EPSILON,
        "checked_batches": SHAPE[0],
        "checked_elements": math.prod(SHAPE),
        "edge_cases": edge_case_count,
        "max_absolute_error": max_error,
        "tolerance": {"rtol": RTOL, "atol": ATOL},
        "diagnostic": {
            "sample_shape": list(representative.shape),
            "abba": paired,
            "candidate_cpu_profile": operations,
        },
    }, sort_keys=True))


if __name__ == "__main__":
    main()
