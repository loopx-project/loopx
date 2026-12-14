import { useEffect, useRef, useState, type FormEvent } from "react";
import { z } from "zod";
import { ChatApiError, requestJson } from "../../data/chat";
import { useWorkspaceI18n } from "./i18n";

const outcomes = {
  working_session_turn: ["已送入工作会话", "Sent to a working session"],
  todo_update: ["已更新任务", "Task updated"],
  authority_update: ["已更新权威记录", "Authority record updated"],
  design_update: ["已更新设计", "Design updated"],
  no_follow_up: ["无需跟进", "No follow-up"],
} as const;
const statuses = {
  pending: ["待处置", "Awaiting review"],
  not_captured: ["所选信源未收录此消息", "Message missing from the selected source"],
  ambiguous_route: ["多个信源收录了此消息，请指定信源路由", "Multiple sources captured this message. Enter a source route."],
  processed_without_receipt: ["消息已处理，缺少处置回执", "Message processed without a disposition receipt"],
  not_material_review: ["此消息不适用材料处置", "Material review does not apply to this message"],
  inbox_unavailable: ["收件箱不可用", "Inbox unavailable"],
  readback_unavailable: ["无法核实处置回执", "Disposition receipt could not be verified"],
} as const;
const lookupResult = z.discriminatedUnion("status", [
  z.object({status: z.literal("committed"), receipt: z.object({
    effect_kind: z.enum(Object.keys(outcomes) as [keyof typeof outcomes, ...(keyof typeof outcomes)[]]),
    effect_ref: z.string().regex(/^sha256:[0-9a-f]{24}$/),
  })}),
  z.object({status: z.enum(Object.keys(statuses) as [keyof typeof statuses, ...(keyof typeof statuses)[]])}),
]);

export function LarkMaterialLookup({goalId, agents}: Readonly<{goalId: string; agents: readonly string[]}>) {
  const {locale} = useWorkspaceI18n();
  const zh = locale === "zh-CN";
  const [agent, setAgent] = useState("");
  const [message, setMessage] = useState("");
  const [route, setRoute] = useState("");
  const [result, setResult] = useState<z.infer<typeof lookupResult> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  useEffect(() => () => { generation.current++; }, []);
  function reset() {
    generation.current++;
    setBusy(false);
    setError(null);
    setResult(null);
  }
  async function lookup(event: FormEvent) {
    event.preventDefault();
    reset();
    const current = generation.current;
    setBusy(true);
    try {
      const value = lookupResult.parse(await requestJson<unknown>("/api/chat/lark/material-review/read", {
        method: "POST", body: JSON.stringify({
          goal_id: goalId, message_id: message.trim(), agent_id: agent || undefined, route_key: route.trim() || undefined,
        }),
      }));
      if (current === generation.current) setResult(value);
    } catch (cause) {
      const code = cause instanceof ChatApiError ? cause.payload.error_code : null;
      if (current === generation.current) setError(typeof code === "string" ? code : "unknown");
    } finally {
      if (current === generation.current) setBusy(false);
    }
  }
  return <details className="personal-capability-raw-values">
    <summary>{zh ? "查询消息处置" : "Look up a message disposition"}</summary>
    <form className="personal-capability-field-summary" onSubmit={lookup} onChange={reset}>
      <div className="personal-capability-fields">
      {agents.length > 0 && <label>{zh ? "收件箱" : "Inbox"} <select value={agent} onChange={e => setAgent(e.target.value)}>
        <option value="">{zh ? "目标默认收件箱" : "Goal default inbox"}</option>
        {agents.map(id => <option key={id} value={id}>{id}</option>)}
      </select></label>}
      <label>{zh ? "消息 ID" : "Message ID"} <input required value={message} onChange={e => setMessage(e.target.value)} /></label>
      <label>{zh ? "信源路由（可选）" : "Source route (optional)"} <input value={route} onChange={e => setRoute(e.target.value)} /></label>
      </div>
      <div className="personal-capability-actions"><button type="submit" disabled={busy || !message.trim()}>{zh ? "查询" : "Look up"}</button></div>
    <div role="status">{busy && (zh ? "查询中…" : "Looking up…")}
      {error === "extension_doctor_not_ready" ? <p>
        {zh ? "飞书扩展需要重新检查。在此目标的运行环境中执行 " : "Recheck the Lark extension in this goal’s runtime. Run "}
        <code>loopx extension doctor loopx-lark --execute</code>
        {zh ? "，然后重试。若使用自定义运行目录，请在 loopx 后加上相同的 --runtime-root 参数。" : ", then retry. For a custom runtime, include the same --runtime-root option after loopx."}
      </p> : error === "inbox_unavailable" ? (zh ? "所选收件箱不可用。请检查其绑定和扩展启用状态。" : "The selected inbox is unavailable. Check its binding and whether the extension is enabled.")
        : error === "invalid_inbox_lookup" ? (zh ? "请核对消息 ID 和信源路由后重试。" : "Check the message ID and source route, then retry.")
        : error && (zh ? "暂时无法查询，请重试。" : "Lookup unavailable. Please retry.")}
      {result && (result.status === "committed" ? <p>{outcomes[result.receipt.effect_kind][zh ? 0 : 1]} <code>{result.receipt.effect_ref}</code></p>
        : statuses[result.status][zh ? 0 : 1])}
    </div>
    </form>
  </details>;
}
