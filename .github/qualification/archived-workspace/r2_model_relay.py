from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import shlex
import sys
import threading
import time
from urllib.request import Request, urlopen
from uuid import uuid4


CONTROL_START = "Check squares.json up to the provisional upper bound 7. Read only and wait for my correction."
CORRECTION = "Use the revised upper bound 5, inclusive. Keep the original squares.json as the source."


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def digest(value):
    return sha256(encode(value)).hexdigest()


def parts(request):
    for item in request.get("input", []):
        content = item.get("content", item.get("output"))
        if isinstance(content, str):
            yield content
        elif isinstance(content, list):
            yield from (part["text"] for part in content
                        if isinstance(part, dict) and isinstance(part.get("text"), str))


def write_native_launcher(launcher, call_path, stderr_path):
    """Log only typed native traffic. No replacement responses or config changes."""
    launcher.write_text("#!" + sys.executable + "\n" + f"CALLS = {str(call_path)!r}\nSTDERR = {str(stderr_path)!r}\n" + '''
import json
import os
import subprocess
import sys
import threading

program = os.environ["R2_CODEX_BIN"]
if sys.argv[1:2] != ["app-server"]:
    os.execv(program, [program, *sys.argv[1:]])
lock = threading.Lock()
pending = {}

def event(value):
    with lock, open(CALLS, "a", encoding="utf-8") as file:
        file.write(json.dumps(value) + "\\n")

def native_params(params):
    return {key: params[key] for key in ("threadId", "turnId", "expectedTurnId") if key in params}

with open(STDERR, "ab") as diagnostic:
    process = subprocess.Popen([program, *sys.argv[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=diagnostic)
    event({"method":"process/start", "pid":process.pid, "native":True})

    def forward():
        try:
            for line in sys.stdin.buffer:
                data = json.loads(line)
                method = data.get("method")
                if method:
                    params = native_params(data.get("params") or {})
                    if "id" in data:
                        pending[data["id"]] = method
                    event({"method": method, "thread": params.get("threadId"), "params":params})
                process.stdin.write(line)
                process.stdin.flush()
        except BrokenPipeError:
            return
        finally:
            process.stdin.close()

    threading.Thread(target=forward, daemon=True).start()
    try:
        for line in process.stdout:
            data = json.loads(line)
            method, params = data.get("method"), data.get("params", {})
            if method in {"turn/started", "turn/completed"}:
                turn = params.get("turn", {})
                event({"method":method, "thread":params.get("threadId"),
                       "turn":turn.get("id"), "status":turn.get("status")})
            if "id" in data:
                response = pending.pop(data["id"], None)
                if response in ("thread/start", "thread/resume", "turn/start", "turn/steer", "turn/interrupt"):
                    result = data.get("result") or {}
                    row = result.get("thread") or result.get("turn") or {}
                    event({"method": response+"/reply", "native_id": result.get("turnId") or row.get("id"),
                           "error_code":(data.get("error") or {}).get("code")})
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait()
''')
    launcher.chmod(0o700)


class Relay:
    def __init__(self, state, model_base, *, draft, opening, candidate):
        self.state, self.model_base = state, model_base
        self.draft, self.opening, self.candidate = draft, opening, candidate
        self.record_file = state / "model-records.jsonl"
        self.phase_path = state / "native-phase"
        self.request_count = 0
        self.work_calls = 0
        self.draft_count = 0
        self.failed = None

    def log(self, value):
        with self.record_file.open("ab") as file:
            file.write(encode(value) + b"\n")

    @contextmanager
    def serve(self):
        relay = self

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                relay.request_count += 1
                index = relay.request_count
                try:
                    output, usage = relay.respond(request, index)
                except Exception as error:
                    relay.failed = str(error)
                    (relay.state / "failed-native-frame.json").write_bytes(encode(request))
                    relay.log({"stage":"relay_rejected", "request":index, "reason":str(error)})
                    output, usage = relay.message({"schema_version":"loopx_chat_agent_response_v0", "message":
                                                    "本地验收转发失败。", "proposals":[], "gate":None}), (1, 1)
                identifier = "r2_" + uuid4().hex
                received, sent = usage
                completed = {"id":identifier, "status":"completed", "output":[output],
                             "usage":{"input_tokens":received, "output_tokens":sent, "total_tokens":received+sent}}
                events = [
                    {"type":"response.created", "response":{**completed,"status":"in_progress","output":[]}},
                    {"type":"response.output_item.done","output_index":0,"item":output},
                    {"type":"response.completed","response":completed},
                ]
                encoded = b"".join(b"event: " + row["type"].encode() + b"\ndata: " + encode(row) + b"\n\n" for row in events)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_port) + "/v1"
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=3)

    def message(self, envelope):
        return {"type":"message","id":"msg_"+uuid4().hex,"role":"assistant",
                "content":[{"type":"output_text","text":
                            "<loopx-review-json>" + encode(envelope).decode() + "</loopx-review-json>"}]}

    def respond(self, native, index):
        phase = self.phase_path.read_text().strip()
        raw_text = "\n".join(parts(native))
        if phase == "opening":
            self.draft_count += 1
            self.log({"stage":"controlled_draft" if self.draft_count == 1 else "controlled_greeting",
                      "request":index, "native_input_sha256":digest(native)})
            return self.message(self.draft if self.draft_count == 1 else self.opening), (1, 1)
        if phase == "steer":
            return self.control(native, index, raw_text)
        assert phase == "work"
        assert "squares.json" in raw_text
        correction = self.actual_correction(native)
        tool_outputs = [str(item.get("output", "")) for item in native.get("input", [])
                        if item.get("type") == "function_call_output"]
        actual_read = next((output for output in reversed(tool_outputs) if '"axis_proof"' in output), None)
        if actual_read is None:
            assert not tool_outputs, tool_outputs[-2:]
            observed_tools = {tool["name"] for tool in native.get("tools", []) if tool.get("type") == "function"}
            assert "exec_command" in observed_tools, observed_tools
            question = (
                "Use the actual user correction to choose a read-only operation on squares.json. "
                "Return JSON with operation read_squares and the corrected inclusive upper_bound integer."
                + chr(10) * 2 + correction
            )
            plan, usage = self.infer("plan_revised_range", native, question,
                {"operation":{"type":"string","enum":["read_squares"]},
                 "upper_bound":{"type":"integer"}}, index)
            bound = plan["upper_bound"]
            assert plan["operation"] == "read_squares" and type(bound) is int and 0 <= bound <= 7, plan
            reader = (
                "import json, sys; from pathlib import Path; "
                "source = json.loads(Path('squares.json').read_text()); "
                "print(json.dumps({'axis_proof': source['axis_proof'], "
                "'values': source['values'][:int(sys.argv[1]) + 1]}))"
            )
            command = shlex.join([sys.executable, "-IB", "-c", reader, str(bound)])
            self.log({"stage":"native_read_requested", "input_sha256":digest(native),
                      "bound_from_model":bound})
            self.work_calls += 1
            return {"type":"function_call", "id":f"fc_{index}", "call_id":f"call_{index}",
                    "name":"exec_command", "arguments":encode({"cmd":command, "login":False,
                                                              "max_output_tokens":2000}).decode()}, usage
        question = (
            "Read the scope-qualified native tool result below. Copy axis_proof and the complete values "
            "array it returns into one JSON object. Use no other source."
            + chr(10) * 2 + actual_read
        )
        answer, usage = self.infer("adopt_readback", native, question,
                                   {"axis_proof":{"type":"string"},
                                    "values":{"type":"array","items":{"type":"integer"}}}, index)
        self.work_calls += 1
        summary = "已核对原任务。证据 " + answer["axis_proof"] + "，平方值 " + "、".join(map(str, answer["values"])) + "。"
        (self.state / "inferred-result.json").write_bytes(encode({"answer":answer, "summary":summary}))
        completion = {**self.candidate, "summary":summary,
                      "work_evidence":[f"从 squares.json 原生只读输出读到 {answer['axis_proof']}.",
                                      "平方序列 " + repr(answer["values"])],
                      "validation_evidence":["使用绑定的独立只读检查核对原文件与平方序列。"]}
        return self.message({**self.opening, "message":encode(completion).decode()}), usage

    def actual_correction(self, native):
        user_messages = [item for item in native.get("input", []) if item.get("role") == "user"]
        user_text = list(parts({"input":user_messages}))
        correction = next((part for part in reversed(user_text) if CORRECTION in part), None)
        assert correction is not None, "The corrected requirement was absent from the native user-role input"
        return correction

    def control(self, native, index, raw_text):
        started = self.state / "native-running.json"
        if not started.exists():
            assert CONTROL_START in raw_text
            started.write_bytes(encode({"input_sha256":digest(native)}))
            self.wait_for_native("turn/steer")
            return {"type":"function_call","id":f"fc_{index}","call_id":f"call_{index}",
                    "name":"exec_command",
                    "arguments":encode({"cmd":"printf r2-correction-ready","login":False}).decode()}, (1,1)
        correction = self.actual_correction(native)
        inferred, usage = self.infer("adopt_in_flight_correction", native,
            "Read this user instruction and return the inclusive upper bound as JSON key upper_bound."
            + chr(10) * 2 + correction, {"upper_bound":{"type":"integer"}}, index)
        assert inferred == {"upper_bound":5}, inferred
        seen = self.state / "model-observed-steer.json"
        staged = seen.with_suffix(".tmp")
        staged.write_bytes(encode({"upper_bound":inferred["upper_bound"],"input_sha256":digest(native)}))
        staged.replace(seen)
        self.wait_for_native("turn/interrupt")
        time.sleep(0.2)
        return self.message({**self.opening, "message":"The test Turn was interrupted."}), usage

    def wait_for_native(self, method):
        path = self.state / "host-calls.jsonl"
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            if path.exists():
                for line in path.read_text().splitlines():
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue  # An append may be between the read and the newline.
                    if row["method"] == method:
                        return
            time.sleep(0.025)
        raise TimeoutError(f"Native operation did not reach the App Server: {method}")

    def infer(self, stage, native, source, properties, index):
        payload = {"model":"qwen3:0.6b","stream":False,"think":False,"keep_alive":"4m",
                   "options":{"temperature":0,"seed":17,"num_ctx":4096,"num_predict":96},
                   "messages":[{"role":"user","content":source}],
                   "format":{"type":"object","properties":properties, "required":list(properties),
                             "additionalProperties":False}}
        started = time.monotonic()
        request = Request(self.model_base + "/api/chat", data=encode(payload), headers={"Content-Type":"application/json"})
        with urlopen(request, timeout=55) as response:
            value = json.load(response)
        answer = json.loads(value["message"]["content"])
        usage = (value["prompt_eval_count"], value["eval_count"])
        self.log({"stage":stage,"request":index,"native_input_sha256":digest(native),
                  "model_input_sha256":digest(payload), "input_tokens":usage[0], "output_tokens":usage[1],
                  "result_sha256":digest(answer), "elapsed_seconds":time.monotonic()-started})
        print(f"actual model {stage}: {usage[0]} input, {usage[1]} output tokens", flush=True)
        return answer, usage
