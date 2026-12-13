import json
import os
import time
import urllib.error
import urllib.request
from typing import Any


class LLMClient:
    """Model-routed JSON/text gateway with safe fallback for offline/rate-limited runs."""

    def __init__(self) -> None:
        self.api_key = os.getenv("OPENAI_API_KEY", "").strip()
        self.base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        self.fast_model = os.getenv("LLM_FAST_MODEL", "gpt-4o-mini")
        self.strong_model = os.getenv("LLM_STRONG_MODEL", "gpt-4o")
        self.total_latency_ms = 0
        self.total_estimated_tokens = 0

    def _call_remote(self, model: str, system_prompt: str, user_prompt: str, json_mode: bool = True) -> str | None:
        if not self.api_key:
            return None
        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            url=f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                self.total_latency_ms += elapsed_ms
                usage = body.get("usage", {})
                self.total_estimated_tokens += int(usage.get("total_tokens", 0))
                return body["choices"][0]["message"]["content"]
        except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError):
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            self.total_latency_ms += elapsed_ms
            return None

    def complete_json(
        self,
        task_tier: str,
        system_prompt: str,
        user_prompt: str,
        fallback_fn: Any,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        model = self.strong_model if task_tier == "strong" else self.fast_model
        t0 = time.perf_counter()
        raw = self._call_remote(model=model, system_prompt=system_prompt, user_prompt=user_prompt, json_mode=True)
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed, {
                        "mode": "remote_llm",
                        "model": model,
                        "latency_ms": int((time.perf_counter() - t0) * 1000),
                    }
            except json.JSONDecodeError:
                pass

        result = fallback_fn()
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        self.total_latency_ms += elapsed_ms
        est_tokens = max(40, (len(system_prompt) + len(user_prompt)) // 4)
        self.total_estimated_tokens += est_tokens
        return result, {
            "mode": "deterministic_fallback",
            "model": f"fallback-{task_tier}",
            "latency_ms": elapsed_ms,
            "estimated_tokens": est_tokens,
        }
