import os
from typing import Any, Dict, List

import requests

from .base_provider import BaseProvider


class DeepSeekProvider(BaseProvider):
    def generate(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float = 0.1,
        max_tokens: int = 800,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        api_key = os.getenv("DEEPSEEK_API_KEY")
        base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

        if not api_key:
            raise ValueError("DEEPSEEK_API_KEY is missing in .env")
        if not model:
            model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

        url = f"{base_url.rstrip('/')}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        response = requests.post(url, headers=headers, json=payload, timeout=60)
        response.raise_for_status()
        data = response.json()

        content = (
            data.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
        )

        return {
            "provider": "deepseek",
            "model": model,
            "content": content,
            "raw": data,
        }