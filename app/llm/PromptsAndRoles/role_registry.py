from importlib import import_module
from pathlib import Path
from typing import Any, Dict


BASE_DIR = Path(__file__).resolve().parent


def get_role_config(role_name: str) -> Dict[str, Any]:
    role_name = role_name.strip()
    module_path = f"app.llm.PromptsAndRoles.{role_name}.role"

    try:
        module = import_module(module_path)
    except ModuleNotFoundError as exc:
        raise ValueError(f"Role '{role_name}' not found") from exc

    config = getattr(module, "ROLE_CONFIG", None)
    if not isinstance(config, dict):
        raise ValueError(f"ROLE_CONFIG missing or invalid for role '{role_name}'")

    return config


def load_prompt_text(role_name: str) -> str:
    prompt_path = BASE_DIR / role_name / "prompt.txt"
    if not prompt_path.exists():
        raise ValueError(f"Prompt file not found for role '{role_name}' at {prompt_path}")
    return prompt_path.read_text(encoding="utf-8").strip()