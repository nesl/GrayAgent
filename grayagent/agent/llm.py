"""OpenAI-compatible chat client (vLLM server or any OpenAI-compatible endpoint).

For the open models, serve the model with vLLM's OpenAI-compatible server with a reasoning parser (so the thinking
trace arrives in ``reasoning_content``) and tool calling enabled, e.g.
  vllm serve Qwen/Qwen3.6-35B-A3B --reasoning-parser qwen3 --enable-auto-tool-choice --tool-call-parser <parser>
Endpoint and key come from the model config; the environment variables OPENAI_BASE_URL and OPENAI_API_KEY, when
set, override the config's base_url and api_key (so no endpoint or key needs to be written into a config file).
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional


@dataclass
class ModelConfig:
    base_url: str
    model: str
    api_key: str = "EMPTY"
    temperature: float = 0.0
    max_tokens: int = 16384
    seed: Optional[int] = 0
    enable_thinking: bool = True
    timeout_s: float = 900.0
    label: Optional[str] = None
    # sampling parameters left out of the request when None (the greedy configs set none of them)
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    min_p: Optional[float] = None
    presence_penalty: Optional[float] = None
    repetition_penalty: Optional[float] = None
    context_limit: Optional[int] = None     # the server's --max-model-len, for harnesses that budget the prompt
    # extra chat-template arguments merged after enable_thinking (e.g. {"preserve_thinking": false}); None = none,
    # so every existing config sends exactly the same request as before
    chat_template_kwargs: Optional[dict] = None
    # request parameters left out entirely (API compatibility, e.g. ["temperature", "seed", "max_tokens", "extra_body"]
    # for an OpenAI-compatible bridge that rejects or ignores them); None = none, so existing configs are unchanged
    omit_params: Optional[list] = None


def load_config(path: Path) -> ModelConfig:
    d = json.loads(Path(path).read_text())
    d = {k: v for k, v in d.items() if not k.startswith("_")}          # "_comment" etc.
    if os.environ.get("OPENAI_BASE_URL"):
        d["base_url"] = os.environ["OPENAI_BASE_URL"]
    if os.environ.get("OPENAI_API_KEY"):
        d["api_key"] = os.environ["OPENAI_API_KEY"]
    return ModelConfig(**d)


# Appended to a truncated reasoning trace before the model is asked to continue it (the thinking-budget
# recipe in the Qwen3 model cards); the model then closes its thinking and replies.
CLOSE_THINKING = ("\n\nConsidering the limited time, I have to give the solution based on the thinking "
                  "directly now.\n")
CLOSE_MAX_TOKENS = 4096


class Client:
    def __init__(self, cfg: ModelConfig) -> None:
        from openai import OpenAI
        self.cfg = cfg
        self._c = OpenAI(base_url=cfg.base_url, api_key=cfg.api_key, timeout=cfg.timeout_s,
                         max_retries=1)
        self.n_calls = 0
        self.tokens = {"prompt": 0, "completion": 0}
        # set by a harness: a reply cut off at max_tokens inside its reasoning is continued once with
        # CLOSE_THINKING appended, so the model answers from the reasoning it has (see _close)
        self.close_truncated = False

    def chat(self, messages: list[dict], tools: Optional[list] = None, tool_choice: str = "auto",
             max_tokens: Optional[int] = None, continue_final: bool = False) -> dict:
        """`tools` (OpenAI function schemas) enables native tool calling; the server must run with
        --enable-auto-tool-choice --tool-call-parser. tool_choice="none" keeps the tools in the prompt
        but makes the reply plain text. Without `tools` the request is unchanged. `continue_final`
        continues the last (assistant) message instead of starting a new turn."""
        out = self._chat(messages, tools, tool_choice, max_tokens, continue_final)
        if (self.close_truncated and not continue_final and out["finish_reason"] == "length"
                and not out["content"].strip() and not out.get("tool_calls")):
            out = self._close(messages, tools, tool_choice, out)
        return out

    def _close(self, messages, tools, tool_choice, first: dict) -> dict:
        """Continue a reply truncated in its reasoning: the reasoning so far plus CLOSE_THINKING is sent as
        the start of the assistant turn, and the model continues it (closing </think> and replying)."""
        reasoning = first["reasoning"] + CLOSE_THINKING
        second = self._chat(messages + [{"role": "assistant", "content": "", "reasoning_content": reasoning}],
                            tools, tool_choice, CLOSE_MAX_TOKENS, True)
        u1, u2 = first["usage"], second["usage"]
        out = dict(second)
        # the reasoning parser files the whole continuation (it starts inside <think>) under reasoning even
        # when the model closed its thinking and replied, so a continuation without content is the reply
        if not second["content"].strip():
            out["content"] = second["reasoning"].strip()
        out.update({"reasoning": reasoning,
                    "usage": {"prompt_tokens": u1.get("prompt_tokens"),
                              "completion_tokens": (u1.get("completion_tokens") or 0)
                              + (u2.get("completion_tokens") or 0),
                              "close_prompt_tokens": u2.get("prompt_tokens")},
                    "latency_s": round(first["latency_s"] + second["latency_s"], 2),
                    "closed_after_truncation": True, "first_finish_reason": first["finish_reason"]})
        return out

    def _chat(self, messages, tools, tool_choice, max_tokens, continue_final) -> dict:
        t0 = time.time()
        kw = {"tools": tools, "tool_choice": tool_choice} if tools else {}
        c = self.cfg
        if c.top_p is not None:
            kw["top_p"] = c.top_p
        if c.presence_penalty is not None:
            kw["presence_penalty"] = c.presence_penalty
        extra = {"chat_template_kwargs": {"enable_thinking": c.enable_thinking, **(c.chat_template_kwargs or {})}}
        extra.update({k: v for k, v in (("top_k", c.top_k), ("min_p", c.min_p),
                                        ("repetition_penalty", c.repetition_penalty)) if v is not None})
        if continue_final:
            extra.update({"add_generation_prompt": False, "continue_final_message": True})
        req = dict(model=c.model, messages=messages, temperature=c.temperature,
                   max_tokens=max_tokens or c.max_tokens, seed=c.seed, extra_body=extra, **kw)
        for k in (c.omit_params or ()):
            req.pop(k, None)
        resp = self._c.chat.completions.create(**req)
        self.n_calls += 1
        raw = resp.model_dump()
        u = raw.get("usage") or {}
        self.tokens["prompt"] += u.get("prompt_tokens") or 0
        self.tokens["completion"] += u.get("completion_tokens") or 0
        msg = raw["choices"][0]["message"]
        out = {
            "content": msg.get("content") or "",
            "reasoning": msg.get("reasoning_content") or msg.get("reasoning") or "",
            "finish_reason": raw["choices"][0].get("finish_reason"),
            "usage": u,
            "latency_s": round(time.time() - t0, 2),
        }
        if tools:
            out["tool_calls"] = [{"id": c.get("id"), "name": (c.get("function") or {}).get("name"),
                                  "arguments": (c.get("function") or {}).get("arguments")}
                                 for c in (msg.get("tool_calls") or [])]
        return out

    def config_dict(self) -> dict:
        d = asdict(self.cfg)
        d["api_key"] = "<redacted>"
        return d


def extract_json(text: str) -> Optional[Any]:
    """Last top-level JSON object in `text` (tolerates ```json fences).
    Objects nested inside an earlier parsed object are skipped."""
    text = re.sub(r"```(?:json)?", "", text)
    best, pos = None, 0
    while True:
        start = text.find("{", pos)
        if start < 0:
            return best
        depth, in_str, esc, end = 0, False, False, None
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end is None:
            return best
        try:
            obj = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pos = start + 1
            continue
        if isinstance(obj, dict):
            best = obj
        pos = end + 1
