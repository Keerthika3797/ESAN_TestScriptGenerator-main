from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _normalize_action(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text == "fill":
        return "input"
    return text


def _to_epoch_millis(value: Any) -> Optional[int]:
    if value is None:
        return None

    if isinstance(value, (int, float)):
        return int(value)

    text = str(value).strip()
    if not text:
        return None

    # ISO format like 2026-03-16T06:10:35.600Z
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"

    try:
        from datetime import datetime
        dt = datetime.fromisoformat(text)
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def _flatten_steps_data(steps_data: Any) -> List[Dict[str, Any]]:
    flat: List[Dict[str, Any]] = []

    if isinstance(steps_data, list):
        for item in steps_data:
            if isinstance(item, dict):
                flat.append(item)
        return flat

    if isinstance(steps_data, dict):
        for _, value in steps_data.items():
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        flat.append(item)
        return flat

    raise ValueError("Unsupported steps.json format")


def _is_step_xpath_valid(step: Dict[str, Any]) -> bool:
    xpath = step.get("xpath")
    status = step.get("xpathStatus")

    if not xpath or str(xpath).strip() == "":
        return False

    if str(status).strip().lower() != "success":
        return False

    attempts = []
    xpath_attempts = step.get("xpathAttempts")
    llm_attempts = step.get("llmAttempts")

    if isinstance(xpath_attempts, list):
        attempts.extend(xpath_attempts)
    if isinstance(llm_attempts, list):
        attempts.extend(llm_attempts)

    if not attempts:
        return False

    for attempt in attempts:
        if not isinstance(attempt, dict):
            continue
        validation = attempt.get("validation") or {}
        if validation.get("is_valid") is True:
            return True

    return False


def _match_step_to_action(step: Dict[str, Any], action: Dict[str, Any]) -> Tuple[bool, List[str]]:
    reasons: List[str] = []

    step_action = _normalize_action(step.get("operation"))
    metadata_action = _normalize_action(action.get("action"))
    if step_action != metadata_action:
        reasons.append(f"action mismatch: step={step_action}, metadata={metadata_action}")

    step_page_url = str(step.get("pageUrl") or "").strip()
    metadata_page_url = str(action.get("pageUrl") or "").strip()
    if step_page_url != metadata_page_url:
        reasons.append("pageUrl mismatch")

    step_ts = _to_epoch_millis(step.get("timestamp"))
    metadata_ts = _to_epoch_millis(action.get("timestamp"))
    if step_ts != metadata_ts:
        reasons.append(f"timestamp mismatch: step={step_ts}, metadata={metadata_ts}")

    step_html = str(step.get("outerHTML") or "").strip()
    metadata_html = str(((action.get("element") or {}).get("html")) or "").strip()
    if step_html != metadata_html:
        reasons.append("outerHTML/element.html mismatch")

    return len(reasons) == 0, reasons


class MetadataXPathUpdater:
    def __init__(self, artifacts_base_path: str | Path):
        self.artifacts_base_path = Path(artifacts_base_path)

    def update_for_test(self, test_name: str) -> Dict[str, Any]:
        session_dir = self.artifacts_base_path / test_name
        steps_path = session_dir / "steps.json"
        metadata_path = session_dir / "metadata.json"
        failed_path = session_dir / "failed_xpaths.json"

        if not steps_path.exists():
            raise FileNotFoundError(f"steps.json not found: {steps_path}")
        if not metadata_path.exists():
            raise FileNotFoundError(f"metadata.json not found: {metadata_path}")

        with open(steps_path, "r", encoding="utf-8") as f:
            steps_data = json.load(f)

        with open(metadata_path, "r", encoding="utf-8") as f:
            metadata = json.load(f)

        metadata_updated = deepcopy(metadata)
        actions = metadata_updated.get("actions")
        if not isinstance(actions, list):
            raise ValueError("metadata.json does not contain a valid 'actions' list")

        flat_steps = _flatten_steps_data(steps_data)

        if len(flat_steps) != len(actions):
            raise ValueError(
                f"steps/actions count mismatch: steps={len(flat_steps)}, metadata_actions={len(actions)}"
            )

        failed_entries: List[Dict[str, Any]] = []
        updated_count = 0
        unchanged_count = 0

        for index, (step, action) in enumerate(zip(flat_steps, actions), start=1):
            matched, reasons = _match_step_to_action(step, action)
            if not matched:
                raise ValueError(
                    f"Step/action mismatch at index {index}: {'; '.join(reasons)}"
                )

            selector = ((action.get("element") or {}).get("selector")) or {}
            old_xpath = selector.get("xpath")
            new_xpath = step.get("xpath")

            if _is_step_xpath_valid(step):
                selector["xpath"] = new_xpath
                updated_count += 1
            else:
                unchanged_count += 1
                failed_entries.append(
                    {
                        "stepIndex": index,
                        "detail": step.get("detail"),
                        "operation": step.get("operation"),
                        "pageUrl": step.get("pageUrl"),
                        "timestamp": step.get("timestamp"),
                        "generatedXPath": step.get("xpath"),
                        "xpathStatus": step.get("xpathStatus"),
                        "xpathReason": step.get("xpathReason"),
                        "oldMetadataXPath": old_xpath,
                        "outerHTML": step.get("outerHTML"),
                    }
                )

        with open(metadata_path, "w", encoding="utf-8") as f:
            json.dump(metadata_updated, f, indent=2, ensure_ascii=False)

        with open(failed_path, "w", encoding="utf-8") as f:
            json.dump(failed_entries, f, indent=2, ensure_ascii=False)

        return {
            "status": "success",
            "test_name": test_name,
            "metadata_path": str(metadata_path),
            "failed_xpaths_path": str(failed_path),
            "total_steps": len(flat_steps),
            "updated_count": updated_count,
            "unchanged_count": unchanged_count,
        }