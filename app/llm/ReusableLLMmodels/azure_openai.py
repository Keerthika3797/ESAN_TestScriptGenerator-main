import os
from typing import Any, Dict, List

import requests

from .base_provider import BaseProvider


class AzureOpenAIProvider(BaseProvider):
    def generate(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float = 0.1,
        max_tokens: int = 800,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        api_key = os.getenv("AZURE_OPENAI_KEY")
        endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
        api_version = os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21")

        if not api_key:
            raise ValueError("AZURE_OPENAI_KEY is missing in .env")
        if not endpoint:
            raise ValueError("AZURE_OPENAI_ENDPOINT is missing in .env")
        if not model:
            raise ValueError("Azure model/deployment name is required")

        url = f"{endpoint.rstrip('/')}/openai/deployments/{model}/chat/completions?api-version={api_version}"

        headers = {
            "Content-Type": "application/json",
            "api-key": api_key,
        }

        payload = {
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
            "provider": "azure_openai",
            "model": model,
            "content": content,
            "raw": data,
        }