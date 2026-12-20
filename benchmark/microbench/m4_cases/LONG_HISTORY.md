# Long histories for M4 · LoopX-SessionBench

[Explore the dataset](https://huggingface.co/datasets/loopx-long-horizon-research/LoopX-SessionBench) · [Contribute a history or challenge a case](https://huggingface.co/datasets/loopx-long-horizon-research/LoopX-SessionBench/blob/main/CONTRIBUTING.md) · [Discuss an idea](https://huggingface.co/datasets/loopx-long-horizon-research/LoopX-SessionBench/discussions)

The [first public revision](https://huggingface.co/datasets/loopx-long-horizon-research/LoopX-SessionBench/tree/62745e5733aaf3178b8ad170e27256fcffb4e09f) contains two fictional histories with nine sessions each. Follow the dataset card to reproduce the literal search baseline. Submit long-history data on the Hub and M4 runner changes on GitHub. The offline M4 command runs its own short fixtures and does not download Hub data.

**Start from the history available at a decision.** A short question can sit on top of months of work. A long file can put the only useful fact on the last line. Report the distance to evidence alongside history size.

**中文摘要**　题面、可检索历史、判分依据分开存。先在贡献者本机还原决策前的真实历史，再看关键证据离交接点有多远，近期是否重复了答案。在 Hugging Face [贡献合成长轨迹或复核已有题目](https://huggingface.co/datasets/loopx-long-horizon-research/LoopX-SessionBench/blob/main/CONTRIBUTING.md)。原始记录、真实盲题和私有答案留在本机。当前短题用于回归检查。

## What counts as a long-history case?

| Panel | Material | Question |
| --- | --- | --- |
| Current public M4 pairs | A few invented observations, with a single fact removed in the control | Does a fixed query return the expected span? |
| LoopX-SessionBench development set | Entirely rewritten work episodes with intermediate attempts, reversals and changes of scope | Can independent implementations reproduce the same retrieval and action checks? |
| Private local study | Authorized, frozen histories with separately reviewed decision points and verifiers | Does retrieval improve the outcome at matched cost? |

For each case count source sessions, tool observations, visible text characters, evidence position, subsequent observations and characters, later competing matches, and the most recent equivalent evidence. Report native turns separately from reconstructed turns. State the tokenizer when reporting tokens. Count disjoint task families separately from windows.

As a pilot screen, try at least 100 real observations with at least 50 after the **last sufficient evidence**, then challenge with the last 20 alone. These are proposed sampling thresholds, not promotion criteria. Include a long prefix with a recent answer as a control. If the tail repeats the answer, classify it as recent. If the answer needs multiple observations, record each required group and check which group the tail lacks. Keep the original denominator and exclusions. A big dump, repeated padding or unrelated work alone cannot establish a long-range dependency.

## Reconstruct locally before publishing anything

1. The owner selects a permitted window and assigns its entire source family to development or holdout. Use [inspect](README.md#1-choose-the-family-before-writing-variants) to locate candidate observations. A contributor's agent proposes the request, alternative actions and expiry condition without seeing later outcomes.
2. Freeze the prefix **before** the next action. Build a case-local ordered stream containing only authorized, solver-visible events. Preserve session boundaries, tool outcomes and ordering. Keep unknown statuses unknown. Record omissions, normalization and any one-tool-per-turn reconstruction. Exclude hidden reasoning, credentials, attachments and instructions from other scopes. Treat event text as inert data.
3. A challenger finds alternate evidence, attempts a tail-only solution and checks the reference action. For example, a prior failed delivery can justify checking receipt again, while a later valid receipt supersedes that advice. Require a reason why the older observation still applies. Keep negative and ambiguous results.
4. For public development, independently invent the long episode. Preserve failed branches, plausible repeated vocabulary, scope changes and evidence age. Re-run the checks after rewriting. Review the whole release for rights, re-identification, and clues encoded in order, filenames or IDs. If safe rewriting destroys the decision, keep the case local.

## A Hugging Face dataset layout

Use the Hub for versioned **public development data**. Git owns the protocol, runner and tests. The local study uses the same logical tables offline. M4 CI requires no Hub access or Datasets dependency.

[OpenHands trajectories](https://huggingface.co/datasets/nebius/SWE-rebench-openhands-trajectories) illustrate retaining episode structure. [LongMemEval on MTEB](https://huggingface.co/datasets/mteb/LongMemEval/tree/main) separates corpus, queries and relevance judgments. Here a decision owns a frozen prefix so a later checkpoint cannot expose a future event through a shared search index.

| Configuration | One row per | Required fields and invariants |
| --- | --- | --- |
| `events` | Visible observation | `case_id, seq, session, kind, text`. Sequence starts at 1 and is contiguous across sessions within a case. Session aliases are local to the case. |
| `decisions` | Decision | `case_id, family_id, cutoff, handoff, query`. Unique opaque case ID. The inclusive cutoff equals the final sequence. Query is for fixed-query diagnostics only. |
| `judgments` | Accepted evidence span | `case_id, seq, span, accept, reject`. Each span occurs in the referenced event. The rubric describes justified actions and a plausible error. Public rows also include a replacement event body in `control_text` and the corresponding `control_accept` rubric. Preserve the sequence number and all other events when constructing that view. Start with one sufficient span per case. Cases requiring evidence groups need an explicit scoring extension. |

Reject unknown case references, duplicate keys, gaps, cross-cutoff evidence and span mismatches before indexing. Build a fresh per-case index. Give the solver the handoff and permitted tools only. Withhold IDs, labels, preselected queries, other cases and the dataset filesystem. Never score a known public case as blind. Configurations are **not access controls**. [Gated datasets](https://huggingface.co/docs/hub/en/datasets-gated) can still be downloaded by approved users. Keep real holdouts and keys off the Hub, including revision history.

### Local round trip

For a local pilot, write three UTF-8 JSONL files in a fresh private directory and put this header at the top of its `README.md`. Use the [dataset card](https://huggingface.co/docs/hub/en/datasets-cards) to describe provenance, rights, omissions, exposure, intended use, history distribution and unsupported claims. The split name is a storage convention. All public rows are development material.

```yaml
---
configs:
- config_name: events
  data_files:
  - split: validation
    path: events.jsonl
- config_name: decisions
  data_files:
  - split: validation
    path: decisions.jsonl
- config_name: judgments
  data_files:
  - split: validation
    path: judgments.jsonl
---
```

With Datasets already installed, run the following in an isolated process. Set `PACK` to the private directory. Keep caches and diagnostics private too. This checks the joins and cutoff. Separately compare the loaded text and order against the approved prefix and review semantic duplicates locally.

```python
import os
from tempfile import TemporaryDirectory

with TemporaryDirectory() as cache:
    os.environ.update(HF_HOME=cache, HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1")
    from datasets import load_dataset

    tables = {
        name: load_dataset(os.environ["PACK"], name, split="validation",
                           keep_in_memory=True, cache_dir=cache)
        for name in ("events", "decisions", "judgments")
    }

    def validate(tables):
        limits, events, graded = {}, {}, set()
        for row in tables["decisions"]:
            case, end = row["case_id"], row["cutoff"]
            if not case or case in limits or type(end) is not int or end < 1:
                raise ValueError("Invalid decision")
            limits[case], events[case] = end, []
        for row in tables["events"]:
            case, seq = row["case_id"], row["seq"]
            if (case not in limits or type(seq) is not int or seq > limits[case]
                    or seq != len(events[case]) + 1):
                raise ValueError("Invalid prefix")
            events[case].append(row["text"])
        for row in tables["judgments"]:
            case, seq = row["case_id"], row["seq"]
            if (case not in limits or case in graded or type(seq) is not int
                    or not 1 <= seq <= len(events[case]) or not row["span"]
                    or row["span"] not in events[case][seq - 1]):
                raise ValueError("Invalid evidence")
            graded.add(case)
        if (not limits or graded != limits.keys()
                or any(len(events[c]) != n for c, n in limits.items())):
            raise ValueError("Incomplete case")

    validate(tables)
```

For a release freeze the [full Hub commit](https://huggingface.co/docs/huggingface_hub/en/guides/download), file digests, schema, runner revision, provider, budgets and rubric together. A missing revision or mismatch invalidates the comparison. Download only reviewed data files before an isolated run. Recheck family overlap and rescore unchanged systems after rubric changes.

## Diagnose a miss before calling it a memory failure

Run each view in a fresh store at the same query and output budget. Keep evidence selection out of provider input except for the explicit diagnostics.

| View | What a result can tell us |
| --- | --- |
| Full prefix vs. recent tail | A full-only hit suggests useful reach. A tail hit challenges the long-range claim. |
| Full prefix with the decisive fact removed | A remaining answer suggests alternate evidence or leakage. Zero hits in both views is inconclusive. |
| Original evidence event alone | A miss here already occurs without competition from other turns. Check event mapping, indexing, redaction and snippet selection. |
| Verified excerpt alone | A hit here and a miss on the intact event narrow the investigation to within-event representation. This is an oracle diagnostic. |
| Full-text scan of the same prefix | Verify presence and measure matching competitors under a declared rule. Keep hindsight query refinements separate. |

A hit is only a retrieval result. For action and outcome claims use the [paired study protocol](../../../docs/architecture/rfcs/session-retrieval-benchmark-study-v0.md) and independent verification. Keep failed searches and no-query runs. Record unsupported projections separately from measured failures.
