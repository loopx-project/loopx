# KernelBench RMSNorm verification

Run a local correctness check for the RMSNorm shape from
[KernelBench level 1 case 36](https://github.com/ScalingIntelligence/KernelBench/blob/423217d9fda91e0c2d67e4a43bf62f96f6d104f1/KernelBench/level1/36_RMSNorm_.py).
The logical input has shape `(112, 64, 512, 512)`. The implementation normalizes
along the 64-feature dimension with epsilon `1e-5` and no learned weights.

With PyTorch 2.9.1 installed in an isolated Python environment, run the CPU
check from the repository root.

```sh
python examples/domain-packs/ai-infra-perf-pack/rmsnorm_cpu.py
```

On a Mac with [PyTorch MPS support](https://docs.pytorch.org/docs/2.9/notes/mps.html),
add `--device mps` to run the candidate on the Apple GPU. Leave
`PYTORCH_ENABLE_MPS_FALLBACK` unset or set it to `0`. The command exits before
verification when MPS is unavailable or any other value is set. This follows
[PyTorch 2.9.1's fallback check](https://github.com/pytorch/pytorch/blob/v2.9.1/aten/src/ATen/mps/MPSFallback.mm#L72-L81).

The checker uses a seeded CPU generator and streams the independent batch
dimension to limit memory. It compares every element with
[PyTorch's functional RMSNorm](https://docs.pytorch.org/docs/2.9/generated/torch.nn.functional.rms_norm.html)
on CPU after moving features to the last dimension. The public edge cases include
zeros, a tiny value and a noncontiguous view. The command fails on any
mismatch and emits one JSON receipt after all checks pass.

The receipt includes reference–candidate–candidate–reference timings on one
retained batch on the selected device. MPS timings
[synchronize the device](https://docs.pytorch.org/docs/2.9/generated/torch.mps.synchronize.html)
and exclude input and result transfers. The profiler records the five highest
self-CPU operator times, including host dispatch when using MPS. These local
diagnostics cover PyTorch. CUDA/Triton qualification and KernelBench scoring
remain separate runs.

For native Metal diagnostics in a separate PyTorch 2.9.1 run, set
[`PYTORCH_MPS_LOG_PROFILE_INFO=0x50`](https://github.com/pytorch/pytorch/blob/v2.9.1/aten/src/ATen/mps/MPSProfiler.h#L246-L260)
to print operation and CPU fallback statistics to standard error. Several
operations can share a command buffer, so its GPU durations can overlap.

## Triton verification

In a Linux Python environment with Triton 3.5.1 and PyTorch 2.9.1, build the
fused kernel for NVIDIA SM80 without a CUDA device. The command emits the
CUDA binary size and digest.

```sh
python examples/domain-packs/ai-infra-perf-pack/rmsnorm_triton.py compile-sm80
```

The [Triton interpreter](https://triton-lang.org/main/programming-guide/chapter-3/debugging.html#using-the-interpreter)
checks the same kernel against the CPU reference on one full spatial batch
and three edge cases, including partial tiles and a noncontiguous input.

```sh
TRITON_INTERPRET=1 python examples/domain-packs/ai-infra-perf-pack/rmsnorm_triton.py interpret
```

On a CUDA-enabled PyTorch host, run the `cuda` mode with `TRITON_INTERPRET`
unset to check the kernel on GPU across all 112 batches.

```sh
python examples/domain-packs/ai-infra-perf-pack/rmsnorm_triton.py cuda
```
