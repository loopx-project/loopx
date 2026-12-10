# FlashInfer paged decode verification

Run this CPU check with PyTorch 2.9.1 in an isolated Python environment.

```sh
python examples/domain-packs/ai-infra-perf-pack/flashinfer_paged_decode.py
```

The example uses the published FlashInfer-Bench Qwen3 paged decode definition.
It has 32 query heads, four KV heads, 128 features per head and one token per
page. The candidate reads pages in tiles and updates the softmax normalization
as it goes. A dense FP64 PyTorch oracle checks the BF16 attention output and the
FP32 base-2 log-sum-exp for every query head.
[FlashInfer-Bench definition](https://bench.flashinfer.ai/kernels/gqa_paged_decode_h32_kv4_d128_ps1) ·
[Paper, Appendix A.2](https://arxiv.org/html/2601.00227v1)

The inputs are synthetic and seeded. One fixture uses the paper's illustrated
workload dimensions, with one query, eight allocated pages and seven selected
pages. Additional fixtures exercise page indirection, empty requests, tile
boundaries, noncontiguous storage and large logits. Literal expected values
also check KV head grouping and the empty-request outputs.

The command emits a JSON correctness receipt with tolerances and maximum errors
after all checks pass. It exits nonzero on a mismatch. This example provides
local CPU correctness evidence. GPU execution, official TraceSet workloads and
sealed verification require their own runs.
