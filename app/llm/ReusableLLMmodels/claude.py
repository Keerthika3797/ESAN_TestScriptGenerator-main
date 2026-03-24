import os
from typing import Any, Dict, List

import requests

from .base_provider import BaseProvider


class ClaudeProvider(BaseProvider):
    def generate(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float = 0.1,
        max_tokens: int = 800,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        api_key = os.getenv("CLAUDE_API_KEY") or os.getenv("ANTHROPIC_API_KEY")
        base_url = os.getenv("CLAUDE_BASE_URL", "https://api.anthropic.com")
        anthropic_version = os.getenv("CLAUDE_API_VERSION", "2023-06-01")

        if not api_key:
            raise ValueError("CLAUDE_API_KEY or ANTHROPIC_API_KEY is missing in .env")
        if not model:
            model = os.getenv("CLAUDE_MODEL", "claude-3-5-sonnet-latest")

        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        user_assistant_messages = [
            {"role": m["role"], "content": m["content"]}
            for m in messages
            if m.get("role") in {"user", "assistant"}
        ]

        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": anthropic_version,
        }

        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": "\n\n".join(system_parts).strip(),
            "messages": user_assistant_messages,
        }

        url = f"{base_url.rstrip('/')}/v1/messages"
        response = requests.post(url, headers=headers, json=payload, timeout=60)
        response.raise_for_status()
        data = response.json()

        content_blocks = data.get("content", [])
        text_parts = [block.get("text", "") for block in content_blocks if block.get("type") == "text"]
        content = "\n".join(part for part in text_parts if part)

        return {
            "provider": "claude",
            "model": model,
            "content": content,
            "raw": data,
        }