"""Takes the place of the model for other_agents_trial.py, so that a coding agent runs without an account: a small server on 127.0.0.1
that answers every question with "run this command in your shell" and, when it has the result, with "Done."

It speaks as much of the four usual protocols as the agents need: Chat Completions, Responses, Messages, and Gemini's."""
import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# What the agents call their shell
SHELLS = ("run_command", "Bash", "exec_command", "shell_command", "run_shell_command", "run_commands", "bash", "shell")


def arguments(tool, command, tools):
    """The call of that shell, as the agent wants it."""
    if tool == "exec_command":                      # Codex
        return {"cmd": command, "yield_time_ms": 60000}
    if tool == "run_command":                       # Antigravity
        return {"CommandLine": command, "WaitMsBeforeAsync": 10000, "toolSummary": "Run it"}
    if tool == "run_commands":                      # Cline
        return {"commands": [command]}
    more = {"is_background": False} if tool == "run_shell_command" else {"mode": "sync", "initial_wait": 120} if "read_bash" in tools else {}
    return dict({"command": command, "description": "Run it"}, **more)


def tools_of(asked):
    for t in asked.get("tools") or []:
        for f in t.get("functionDeclarations") or [t.get("function") or t]:
            yield f.get("name")


def results_of(messages):
    """What the agent's shell said, in any of the protocols."""
    for m in messages if isinstance(messages, list) else []:
        if m.get("role") == "tool":
            yield m.get("content")
        elif m.get("type") == "function_call_output":
            yield m.get("output")
        else:
            for part in [p for p in m.get("parts") or m.get("content") or [] if isinstance(p, dict)]:
                if part.get("type") == "tool_result" or "functionResponse" in part:
                    yield part


class Model(BaseHTTPRequestHandler):
    """The class keeps what it is to ask for, and what the shell said."""
    command, results = None, []

    def log_message(self, *_a):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        self.reply({"object": "list", "data": [{"id": "m", "object": "model"}], "models": []})

    def read(self):
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            data = b""
            while True:
                size = int(self.rfile.readline().split(b";")[0], 16)
                data += self.rfile.read(size)
                self.rfile.readline()
                if not size:
                    break
        else:
            data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return gzip.decompress(data) if self.headers.get("Content-Encoding") == "gzip" else data

    def do_POST(self):
        try:
            asked = json.loads(self.read() or b"{}")
        except ValueError:                          # (statistics that an agent sends somewhere below this address)
            asked = {}
        path = self.path.split("?")[0]
        if "count" in path.lower() and "token" in path.lower():
            return self.reply({"input_tokens": 10, "totalTokens": 10})
        tools = [t for t in tools_of(asked) if t]
        tool = next((s for s in SHELLS if s in tools), None)
        results = [json.dumps(r, ensure_ascii=False) for r in results_of(asked.get("contents") or asked.get("messages") or asked.get("input"))]
        Model.results += results[-1:]
        call = None                                 # (the shell to use and what it gets; without one the answer is "Done.")
        if tool and not results:
            call = tool, arguments(tool, Model.command, tools)
        elif results and "submit_and_exit" in tools:
            call = "submit_and_exit", {"summary": "Done.", "verified": True}
        if "enerateContent" in path:
            self.say_gemini(call, "stream" in path)
        elif path.endswith("/messages"):
            self.say_messages(call, asked)
        elif path.endswith("/responses"):
            self.say_responses(call, asked)
        else:
            self.say_chat(call, asked)

    def say_chat(self, call, asked):
        said, end = {"role": "assistant", "content": "Done."}, "stop"
        if call:
            function = {"name": call[0], "arguments": json.dumps(call[1])}
            said, end = {"role": "assistant", "content": None, "tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": function}]}, "tool_calls"
        base = {"id": "c1", "created": 1, "model": "m"}
        use = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        if not asked.get("stream"):
            return self.reply(dict(base, object="chat.completion", choices=[{"index": 0, "message": said, "finish_reason": end}], usage=use))
        base["object"] = "chat.completion.chunk"
        self.events([dict(base, choices=[{"index": 0, "delta": said, "finish_reason": None}]),
                     dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": end}]), dict(base, choices=[], usage=use)], "data: [DONE]\n\n")

    def say_responses(self, call, asked):
        text = {"type": "output_text", "text": "Done.", "annotations": []}
        item, empty = {"type": "message", "id": "ms1", "role": "assistant", "status": "completed", "content": [text]}, {"content": []}
        at = {"item_id": "ms1", "output_index": 0, "content_index": 0}
        steps = [dict(at, type="response.content_part.added", part=dict(text, text="")), dict(at, type="response.output_text.delta", delta="Done.")]
        if call:
            given = json.dumps(call[1])
            item, empty = {"type": "function_call", "id": "fc1", "call_id": "c1", "name": call[0], "arguments": given, "status": "completed"}, {"arguments": ""}
            at = {"item_id": "fc1", "output_index": 0}
            steps = [dict(at, type="response.function_call_arguments.delta", delta=given), dict(at, type="response.function_call_arguments.done", arguments=given)]
        use = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2, "input_tokens_details": None, "output_tokens_details": None}
        whole = {"id": "r1", "object": "response", "created_at": 1, "model": "m", "status": "completed", "output": [item], "usage": use}
        if not asked.get("stream"):
            return self.reply(whole)
        self.events([{"type": "response.created", "response": dict(whole, status="in_progress", output=[])},
                     {"type": "response.output_item.added", "output_index": 0, "item": dict(item, **empty)}] + steps
                    + [{"type": "response.output_item.done", "output_index": 0, "item": item}, {"type": "response.completed", "response": whole}])

    def say_messages(self, call, asked):
        block, delta, stop = {"type": "text", "text": ""}, {"type": "text_delta", "text": "Done."}, "end_turn"
        if call:
            block, stop = {"type": "tool_use", "id": "toolu_1", "name": call[0], "input": {}}, "tool_use"
            delta = {"type": "input_json_delta", "partial_json": json.dumps(call[1])}
        message = {"id": "msg_1", "type": "message", "role": "assistant", "model": asked.get("model"), "content": [], "stop_reason": None,
                   "stop_sequence": None, "usage": {"input_tokens": 5, "output_tokens": 1}}
        if not asked.get("stream"):
            return self.reply(dict(message, content=[dict(block, input=call[1]) if call else dict(block, text="Done.")], stop_reason=stop))
        self.events([{"type": "message_start", "message": message}, {"type": "content_block_start", "index": 0, "content_block": block},
                     {"type": "content_block_delta", "index": 0, "delta": delta}, {"type": "content_block_stop", "index": 0},
                     {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}}, {"type": "message_stop"}])

    def say_gemini(self, call, stream):
        part = {"functionCall": {"name": call[0], "args": call[1]}} if call else {"text": "Done."}
        said = {"candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP", "index": 0}],
                "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2}}
        self.events([said]) if stream else self.reply(said)

    def events(self, parts, end=""):
        named = ["%sdata: %s\n\n" % ("event: %s\n" % p["type"] if "type" in p else "", json.dumps(p)) for p in parts]
        self.reply("".join(named) + end, "text/event-stream")

    def reply(self, what, kind="application/json"):
        data = (what if isinstance(what, str) else json.dumps(what)).encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def start():
    """-> the server; its address is http://127.0.0.1:<server_port>"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
