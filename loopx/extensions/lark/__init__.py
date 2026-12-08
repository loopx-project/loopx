"""Lark provider implementation owned by the extension layer."""

LARK_EXTENSION_ID = "loopx-lark"
LARK_INBOX_READ_PERMISSION = "lark.inbox.read"
LARK_INBOX_WRITE_PERMISSION = "lark.inbox.write"
LARK_REPLY_PERMISSION = "lark.reply.send"
LARK_COLLECTOR_PERMISSION = "lark.collector.manage"
LARK_REVIEWER_NOTIFICATION_PERMISSION = "lark.reviewer_notification.send"
LARK_PROJECTION_SINK_PERMISSION = "lark.projection_sink.use"
LARK_MIAODA_HTML_PERMISSION = "lark.miaoda_html.publish"
LARK_GOAL_CHANNEL_PERMISSION = "lark.goal_channel.manage"


def goal_inbox_config(
    goal: dict[str, object], *, agent_id: str | None = None
) -> str | None:
    control_plane = (
        goal.get("control_plane") if isinstance(goal.get("control_plane"), dict) else {}
    )
    agent_inboxes = (
        control_plane.get("lark_event_inboxes")
        if isinstance(control_plane.get("lark_event_inboxes"), dict)
        else {}
    )
    inbox = (
        agent_inboxes.get(agent_id)
        if agent_id and isinstance(agent_inboxes.get(agent_id), dict)
        else control_plane.get("lark_event_inbox")
    )
    inbox = inbox if isinstance(inbox, dict) else {}
    if inbox.get("enabled") is not True:
        return None
    return str(inbox.get("config_path") or "").strip() or None
