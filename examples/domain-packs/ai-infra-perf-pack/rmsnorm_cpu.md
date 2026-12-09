# KernelBench RMSNorm CPU verification

Run a local correctness check for the RMSNorm shape from
[KernelBench level 1 case 36](https://github.com/ScalingIntelligence/KernelBench/blob/423217d9fda91e0c2d67e4a43bf62f96f6d104f1/KernelBench/level1/36_RMSNorm_.py).
The logical input has shape `(112, 64, 512, 512)`. The implementation normalizes
along the 64-feature dimension with epsilon `1e-5` and no learned weights.

With PyTorch 2.9.1 installed in an isolated Python environment, run from the
repository root:

```sh
python examples/domain-packs/ai-infra-perf-pack/rmsnorm_cpu.py
```

The checker uses a seeded CPU generator and streams the independent batch
dimension to limit memory. It compares every element with
[PyTorch's functional RMSNorm](https://docs.pytorch.org/docs/2.9/generated/torch.nn.functional.rms_norm.html)
after moving features to the last dimension. The public edge cases include
zeros, a tiny value and a noncontiguous view. The command fails on any
mismatch and emits one JSON receipt after all checks pass.

The receipt includes reference–candidate–candidate–reference timings on one
retained batch and the five highest self-CPU operator times for the candidate.
These are local diagnostics. A separate CUDA or Triton run is required for GPU
qualification and KernelBench scoring.
