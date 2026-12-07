# Third-party notices

## persona

The machine token metering (`packages/daemon/src/machine-usage.ts`, `packages/daemon/src/adapters/transcript-usage.ts`) and the machine usage page (`packages/web/src/machine-usage.ts`, `packages/web/src/components/MachineUsagePage.tsx` — counting rules, chart drawing rules, the today card and the machine cards) follow nwverse/persona's design and adapt parts of its implementation (`server/internal/node/usage.go`, `web/src/lib/tokens.ts`, `web/src/views/machines/Machines.tsx`, `web/src/views/machines/UsageSection.tsx`), rewritten in TypeScript for this repository's daemon and web UI.

MIT License

Copyright (c) 2026 nwverse

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## Calli

Antigravity account isolation and native OAuth login (`packages/daemon/src/adapters/agy-account.ts`,
`code-login.ts`, inline login UI and related account tests) are adapted from Calli
(`maxliux5/calli`, account flow at `d2a6d6f1dc524dd0ce36a73f6674bd74967c950c`,
inline/resumable login at `c9802662b5219395b14e65ba30dfff21230df91b`).

Quote-paste handling is adapted from Calli `b456a10716221f06baee5d62a02f87dd626df460`;
quoted side-chat model selection from `80eb16edbd3e2cc3e2a3c887a2560fe39b6ab209`,
including the current local SideChat preference/catalog refinements. Existing LoopX Workbench
message-draft protections and machine-scoped provenance are retained.

Antigravity model-family/effort selection and legacy preference compatibility are adapted from
Calli `d89d2656d707ba9b152178be4343f9112fd87c72`; the ACP conversation transport and
its protocol fixtures from `96f3dade4c603778d48a494f53753b888b5e1c26`. The port retains
LoopX Workbench's typed login recovery and prompt-submission lifecycle.

Collaboration mail batching and progress semantics are adapted from Calli
`edf2708` and `2ee2853`; member composer controls from `26ad76d`; the shared
conversation panel from `556dc46`; collaboration handover diagnostics from
`f1f7150`; preview cleanup from `fc8fe24`. These were compared against upstream
`cb2b6d687eac522c701659b8b2c629eb7bd233e0`. LoopX connects referenced-thread
previews to its active conversation page, keeps its existing protocol names,
and adds unread-overflow, restart and handover regression coverage.

Overview side-column readers are adapted from Calli `09aebf4`, with the chain
group from `abc2105`, linked-thread layout from `7db2955`, retired-lead labeling
from `a2504cc`, and the historical read boundary from `4d5a108` adapted to the
existing Workbench history reader. LoopX retains its Goal group, shell sizing,
preview isolation and adaptive overview behavior.

Workbench stability fixes, One Context pointers, grouped/lightweight fork
sub-conversations, sidebar snooze/done fold/draft indicators, ThreadPeek
composer alignment, docked terminal, Markdown allowlisted HTML, recent history
cache skeleton, floating side-card/note scoping, and Liquid Glass chrome are
adapted from Calli (`cb2b6d6..68cffdb`, including `8aa0b7e`, `0a0f65c`,
`3ceb7c0`, `66ef16e`, `e081081`, `a0df5bb`, `a6ae44f`, `78213cf`, `68f558d`,
`4a64ae9`, `8c8e66f`, `438b490`, `af054cf`, `7496298`, `f9cef93`, `5fddb74`,
`dc49405`, `68cffdb`). LoopX keeps its `loopx-context` protocol/CLI naming, Control
Plane Steward/Goal workflows, and Composer draft-ownership semantics.

MIT License

Copyright (c) 2026 Calli contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
