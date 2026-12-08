"""Tiny mock of an OpenAI-compatible /v1/chat/completions endpoint, for smoke-testing the agent loop without a model.

  python scripts/mock_openai_server.py PORT

Turn 1 of a job: one query_observations call on the first sensor listed in the prompt (full window).
Later turns: a submit_answer call with an empty answer set. Deterministic; no external access; stop with Ctrl-C / kill.
"""
from __future__ import annotations

import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def reply(body: dict) -> dict:
    msgs = body.get("messages", [])
    user = next((m.get("content") or "" for m in msgs if m.get("role") == "user"), "")
    asked = any(m.get("role") == "tool" for m in msgs)
    if not asked and body.get("tools"):
        m = re.search(r"^  (\S+) at J\S+: ", user, re.M)
        t = re.search(r"queryable range \[0, ([\d.]+)\] s", user)
        call = {"name": "query_observations",
                "arguments": json.dumps({"sensor_id": m.group(1) if m else "X", "start_time": 0,
                                         "end_time": float(t.group(1)) if t else 80})}
    else:
        call = {"name": "submit_answer", "arguments": json.dumps({"answer": {"possible_values": []}})}
    return {"id": "mock-1", "object": "chat.completion", "created": int(time.time()), "model": body.get("model", "mock"),
            "choices": [{"index": 0, "finish_reason": "tool_calls",
                         "message": {"role": "assistant", "content": "", "reasoning_content": "mock reasoning",
                                     "tool_calls": [{"id": f"call_{len(msgs)}", "type": "function", "function": call}]}}],
            "usage": {"prompt_tokens": len(user) // 4, "completion_tokens": 10, "total_tokens": len(user) // 4 + 10}}


class H(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        out = json.dumps(reply(body)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):  # quiet
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
