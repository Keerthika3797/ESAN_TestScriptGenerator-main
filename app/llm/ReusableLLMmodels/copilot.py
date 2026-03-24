import os
from typing import Any, Dict, List

import requests

from .base_provider import BaseProvider


class CopilotProvider(BaseProvider):
    def generate(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float = 0.1,
        max_tokens: int = 800,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        bridge_url = os.getenv("COPILOT_BRIDGE_URL1", "http://localhost:3030/api/copilot/chat")

        if not bridge_url:
            raise ValueError("COPILOT_BRIDGE_URL1 is missing in .env")

        payload = {
            "model": model or os.getenv("COPILOT_MODEL", ""),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        response = requests.post(
            bridge_url,
            json=payload,
            timeout=120,
        )
        response.raise_for_status()

        data = response.json()

        content = ""
        if isinstance(data, dict):
            content = (
                data.get("content")
                or data.get("response")
                or data.get("message", {}).get("content", "")
            )

        return {
            "provider": "copilot",
            "model": model or os.getenv("COPILOT_MODEL", ""),
            "content": content,
            "raw": data,
        }