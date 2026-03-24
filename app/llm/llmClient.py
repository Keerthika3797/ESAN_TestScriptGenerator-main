import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional
import json
from dotenv import load_dotenv

CURRENT_FILE = Path(__file__).resolve()
PROJECT_ROOT = CURRENT_FILE.parents[2]

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(PROJECT_ROOT / ".env")

from app.llm.PromptsAndRoles.role_registry import get_role_config, load_prompt_text
from app.llm.ReusableLLMmodels.azure_openai import AzureOpenAIProvider
from app.llm.ReusableLLMmodels.claude import ClaudeProvider
from app.llm.ReusableLLMmodels.copilot import CopilotProvider
from app.llm.ReusableLLMmodels.deepseek import DeepSeekProvider




def _build_messages(role_prompt: str, input_data: Any) -> list[dict]:
    if isinstance(input_data, (dict, list)):
        user_content = json.dumps(input_data, indent=2)
    else:
        user_content = str(input_data)

    return [
        {"role": "system", "content": role_prompt},
        {"role": "user", "content": user_content},
    ]


def _get_provider(provider_name: str):
    provider_name = provider_name.strip().lower()

    if provider_name in {"azure", "azure_openai", "azure-openai"}:
        return AzureOpenAIProvider()
    if provider_name == "deepseek":
        return DeepSeekProvider()
    if provider_name == "copilot":
        return CopilotProvider()
    if provider_name == "claude":
        return ClaudeProvider()

    raise ValueError(f"Unsupported LLM provider: {provider_name}")


def _resolve_model(provider_name: str, override_model: Optional[str] = None) -> str:
    if override_model:
        return override_model

    provider_name = provider_name.strip().lower()

    if provider_name in {"azure", "azure_openai", "azure-openai"}:
        return os.getenv("LLM_MODEL") or os.getenv("AZURE_OPENAI_MODEL", "")
    if provider_name == "deepseek":
        return os.getenv("LLM_MODEL") or os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    if provider_name == "copilot":
        return os.getenv("LLM_MODEL") or os.getenv("COPILOT_MODEL", "")
    if provider_name == "claude":
        return os.getenv("LLM_MODEL") or os.getenv("CLAUDE_MODEL", "claude-3-5-sonnet-latest")

    return os.getenv("LLM_MODEL", "")


def call_llm(
    input_data: Any,
    role_name: str,
    provider_name: Optional[str] = None,
    model_name: Optional[str] = None,
) -> Dict[str, Any]:
    provider_name = provider_name or os.getenv("LLM_PROVIDER", "azure_openai")

    role_config = get_role_config(role_name)
    prompt_text = load_prompt_text(role_name)
    messages = _build_messages(prompt_text, input_data)

    provider = _get_provider(provider_name)
    model = _resolve_model(provider_name, model_name)

    response = provider.generate(
        messages=messages,
        model=model,
        temperature=role_config.get("temperature", 0.1),
        max_tokens=role_config.get("max_tokens", 800),
    )

    return {
        "role": role_name,
        "provider": response["provider"],
        "model": response["model"],
        "content": response["content"],
        "raw": response["raw"],
    }