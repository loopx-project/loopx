import { useEffect, useState } from "react";
import { z } from "zod";
import { requestJson } from "../../data/chat";
import { phaseLabel } from "../../data/oar-observe";

const observationSchema = z.object({
  kind: z.enum(["idle", "running"]),
  phase: z.enum(["waiting_model", "thinking", "responding", "compacting", "tool"]).optional(),
  last_outcome: z.enum(["completed", "aborted", "failed"]).optional(),
  context_percent: z.number().min(0).max(100).optional(),
});
type Observation = z.infer<typeof observationSchema>;

function statusLabel(value: Observation, zh: boolean): string {
  if (value.kind === "running") {
    if (!value.phase) return zh ? "运行中" : "Running";
    if (value.phase === "tool") return zh ? "调用工具中" : "Using a tool";
    return zh ? { waiting_model: "等待模型", thinking: "思考中", responding: "回复中", compacting: "压缩上下文中" }[value.phase]
      : phaseLabel(value.phase);
  }
  if (!value.last_outcome) return zh ? "空闲" : "Idle";
  return zh ? { completed: "空闲 · 上轮已完成", aborted: "空闲 · 上轮已中止", failed: "空闲 · 上轮失败" }[value.last_outcome]
    : { completed: "Idle · Last turn completed", aborted: "Idle · Last turn aborted", failed: "Idle · Last turn failed" }[value.last_outcome];
}

export function OarSessionStatus({ sessionId, zh }: { sessionId: string; zh: boolean }) {
  const [refresh, setRefresh] = useState(0);
  const [reading, setReading] = useState<Observation | null | "loading" | "error">("loading");
  useEffect(() => {
    const controller = new AbortController();
    setReading("loading");
    void requestJson<unknown>(`/api/chat/sessions/${encodeURIComponent(sessionId)}/oar-status`, {signal: controller.signal})
      .then(raw => {
        const { observation } = z.object({ok: z.literal(true), session_id: z.literal(sessionId), observation: observationSchema.nullable()}).parse(raw);
        if (!controller.signal.aborted) setReading(observation);
      })
      .catch(() => { if (!controller.signal.aborted) setReading("error"); });
    return () => controller.abort();
  }, [refresh, sessionId]);
  return <section aria-label={zh ? "OAR 会话状态" : "OAR session status"}>
    <strong>{zh ? "OAR 会话状态" : "OAR session status"}</strong>
    <p role={reading === "error" ? "alert" : "status"}>
      {reading === "loading" ? (zh ? "正在读取…" : "Reading…")
        : reading === "error" ? (zh ? "暂时无法读取当前会话状态。" : "Status is temporarily unavailable.")
        : !reading ? (zh ? "当前对话未连接 OAR 会话。" : "No live OAR session is attached to this conversation.")
        : [statusLabel(reading, zh), reading.context_percent === undefined ? null
          : (zh ? `上下文已用 ${Math.round(reading.context_percent)}%` : `${Math.round(reading.context_percent)}% of context used`)].filter(Boolean).join(" · ")}
    </p>
    {reading !== "loading" && <button className="personal-action-button" type="button" onClick={() => setRefresh(n => n + 1)}>
      {reading === "error" ? (zh ? "重试" : "Retry") : (zh ? "刷新状态" : "Refresh status")}
    </button>}
  </section>;
}
