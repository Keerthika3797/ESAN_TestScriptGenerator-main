from abc import ABC, abstractmethod
from typing import Any, Dict, List


class BaseProvider(ABC):
    @abstractmethod
    def generate(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float = 0.1,
        max_tokens: int = 800,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        Must return normalized dict:
        {
            "provider": "...",
            "model": "...",
            "content": "...",
            "raw": {...}
        }
        """
        raise NotImplementedError