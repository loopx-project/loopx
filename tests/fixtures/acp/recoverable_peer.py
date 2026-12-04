"""Synthetic ACP peer with an append-only effect and optional receipt readback."""

import json
from pathlib import Path
import sys


def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def main(mode, turn, attempt):
    session = "fixture-session"
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        with Path("methods").open("a") as log:
            print(method, file=log)
        if method == "initialized":
            continue
        if method == "initialize":
            result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
        elif method == "session/new":
            result = {"sessionId": session}
        elif method == "session/load":
            assert request["params"]["sessionId"] == session
            send(
                method="session/update",
                params={
                    "sessionId": session,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "The operation completed."},
                    },
                },
            )
            result = {}
        elif method == "session/prompt":
            with Path("operations").open("a") as output:
                print("incorrect" if mode == "bad-output" else "accepted", file=output)
            if mode not in {"replay-only", "reply-only"}:
                receipt = {"turn": turn, "attempt": attempt, "session": session}
                if mode == "foreign-attempt":
                    receipt["attempt"] = "earlier-dispatch"
                if mode == "foreign-turn":
                    receipt["turn"] = "other-turn"
                if mode == "foreign-session":
                    receipt["session"] = "other-session"
                Path("receipt.json").write_text(json.dumps(receipt))
            if mode not in {"clean", "reply-only"}:
                return  # Effect is visible, but the prompt response never arrives.
            result = {"stopReason": "end_turn"}
        else:
            raise ValueError(method)
        send(id=request["id"], result=result)


if __name__ == "__main__":
    main(*sys.argv[1:])
