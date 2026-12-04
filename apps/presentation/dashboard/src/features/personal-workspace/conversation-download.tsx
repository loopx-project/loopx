import {useState} from "react";
import type {WorkspaceMessage} from "./personal-workspace-model";
import {conversationMarkdown, conversationSnapshot} from "./conversation-export";
import {downloadReport} from "./report-download";

export function ConversationDownload({items, incomplete, zh}: {
  items: readonly WorkspaceMessage[]; incomplete: boolean; zh: boolean;
}) {
  const [failed, setFailed] = useState(false);
  function save(markdown: boolean) {
    try {
      const snapshot = conversationSnapshot(items, incomplete, new Date().toISOString());
      downloadReport(`conversation.${markdown ? "md" : "json"}`, "",
        markdown ? conversationMarkdown(snapshot) : JSON.stringify(snapshot, null, 2));
      setFailed(false);
    } catch {setFailed(true);}
  }
  return <details className="personal-conversation-download">
    <summary>{zh ? "保存对话文本" : "Save conversation text"}</summary>
    <p>{zh ? "仅保存已加载的原文；不包含附件、工具活动或未读历史。文件可能包含私有内容。" : "Save loaded original text only, without attachments, tool activity or unread history. The file may contain private content."}</p>
    {incomplete ? <p>{zh ? "历史尚未完整读取，此文件仅包含当前已加载消息。" : "History is incomplete; this file includes only currently loaded messages."}</p> : null}
    <button type="button" onClick={() => save(true)}>Markdown</button>{" "}
    <button type="button" onClick={() => save(false)}>JSON</button>
    {failed ? <p role="alert">{zh ? "无法开始下载，对话未改变。请重试。" : "Could not start the download. The conversation is unchanged; retry."}</p> : null}
  </details>;
}
