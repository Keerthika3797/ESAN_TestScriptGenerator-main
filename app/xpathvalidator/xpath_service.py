from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from app.xpathvalidator.metadata_xpath_updater import MetadataXPathUpdater
from app.xpathvalidator.rule_engine import generate_rule_based_xpath, apply_xpath_to_step
from app.xpathvalidator.xpath_validator import XPathValidator
from app.llm.llmClient import call_llm


def should_skip_xpath_generation(step: dict) -> bool:
    xpath = step.get("xpath")
    xpath_status = step.get("xpathStatus")
    return bool(xpath and str(xpath).strip() and xpath_status == "success")


class XPathService:
    def __init__(self, artifacts_base_path: str | Path):
        self.artifacts_base_path = Path(artifacts_base_path)
        self.validator_obj = XPathValidator(self.artifacts_base_path)

    def process_steps_file(self, test_name: str) -> Dict[str, Any]:
        steps_path = self._get_steps_path(test_name)

        if not steps_path.exists():
            raise FileNotFoundError(f"steps.json not found: {steps_path}")

        with open(steps_path, "r", encoding="utf-8") as file:
            steps_data = json.load(file)

        updated_steps_data = self._process_steps_data(steps_data, test_name)

        with open(steps_path, "w", encoding="utf-8") as file:
            json.dump(updated_steps_data, file, indent=2, ensure_ascii=False)

        updater = MetadataXPathUpdater(self.artifacts_base_path)
        update_result = updater.update_for_test(test_name)

        return {
            "status": "success",
            "test_name": test_name,
            "steps_path": str(steps_path),
            "metadata_path": update_result["metadata_path"],
            "failed_xpaths_path": update_result["failed_xpaths_path"],
            "updated_count": update_result["updated_count"],
            "unchanged_count": update_result["unchanged_count"],
            "message": "steps.json updated and metadata.json synchronized successfully",
        }

    def _process_steps_data(self, steps_data: Any, test_name: str) -> Any:
        if isinstance(steps_data, list):
            return [self._process_single_step(step, test_name) for step in steps_data]

        if isinstance(steps_data, dict):
            updated_data = {}
            for key, value in steps_data.items():
                if isinstance(value, list):
                    updated_data[key] = [
                        self._process_single_step(step, test_name) for step in value
                    ]
                else:
                    updated_data[key] = value
            return updated_data

        raise ValueError("Unsupported steps.json format")

    def _process_single_step(self, step: dict, test_name: str) -> dict:
        if not isinstance(step, dict):
            return step

        tag_name = (step.get("tagName") or step.get("rootTagFromHtml") or "").strip()
        if not tag_name:
            step["xpath"] = None
            step["xpathStatus"] = "skipped"
            step["xpathReason"] = "Missing tagName/rootTagFromHtml"
            return step

        if should_skip_xpath_generation(step):
            step["xpathReason"] = "Skipped: existing successful XPath reused"
            step["xpathAttempts"] = step.get("xpathAttempts", [])
            return step

        def validator(xpath: str, current_step: dict) -> dict:
            return self.validator_obj.validate(xpath, current_step, test_name)

        # 1) Rule engine first
        rule_result = generate_rule_based_xpath(step, validator)
        updated_step = apply_xpath_to_step(step, rule_result)
        updated_step["xpathAttempts"] = rule_result.get("attempted_rules", [])

        if rule_result.get("status") == "success":
            updated_step["xpathSource"] = "rule"
            updated_step.pop("xpathReason", None)
            return updated_step

        # 2) LLM fallback only if rule engine failed
        llm_result = self._generate_xpath_with_llm(
            step=step,
            test_name=test_name,
            attempted_rules=rule_result.get("attempted_rules", []),
        )

        updated_step["llmAttempts"] = llm_result.get("attempted_xpaths", [])
        updated_step["llmRawResponse"] = llm_result.get("raw_content")
        updated_step["llmParsedResponse"] = llm_result.get("parsed_content")
        updated_step["llmPayloadPreview"] = llm_result.get("payload_preview")

        if llm_result.get("status") == "success":
            updated_step["xpath"] = llm_result.get("xpath")
            updated_step["xpathStatus"] = "success"
            updated_step["xpathSource"] = "llm"
            updated_step["xpathRule"] = "llm_xpathcreator"
            updated_step["xpathReason"] = llm_result.get(
                "reason",
                "LLM-generated XPath validated successfully",
            )
            return updated_step

        updated_step["xpath"] = None
        updated_step["xpathStatus"] = "failed"
        updated_step["xpathReason"] = llm_result.get(
            "reason",
            "Rule engine failed and LLM fallback also did not produce a valid XPath",
        )
        return updated_step

    def _generate_xpath_with_llm(
        self,
        step: dict,
        test_name: str,
        attempted_rules: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        try:
            payload = self._build_llm_payload(step, attempted_rules or [])

            llm_response = call_llm(
                input_data=payload,
                role_name="xpathcreator",
            )

            raw_content = llm_response.get("content", "")
            parsed_content = self._parse_llm_json_content(raw_content)

            candidate_xpaths = self._extract_llm_candidate_xpaths(parsed_content)

            attempted_xpaths = []
            for xpath in candidate_xpaths:
                validation = self.validator_obj.validate(xpath, step, test_name)
                attempted_xpaths.append(
                    {
                        "xpath": xpath,
                        "validation": validation,
                    }
                )

                if validation.get("is_valid"):
                    return {
                        "status": "success",
                        "xpath": xpath,
                        "reason": "LLM-generated XPath validated successfully",
                        "attempted_xpaths": attempted_xpaths,
                        "raw_content": raw_content,
                        "parsed_content": parsed_content,
                        "payload_preview": payload,
                    }

            return {
                "status": "failed",
                "xpath": None,
                "reason": "LLM returned XPath candidates but none validated successfully",
                "attempted_xpaths": attempted_xpaths,
                "raw_content": raw_content,
                "parsed_content": parsed_content,
                "payload_preview": payload,
            }

        except Exception as exc:
            return {
                "status": "failed",
                "xpath": None,
                "reason": f"LLM fallback error: {exc}",
                "attempted_xpaths": [],
                "raw_content": None,
                "parsed_content": None,
                "payload_preview": self._build_llm_payload(step, attempted_rules or []),
            }

    def _build_llm_payload(
        self,
        step: dict,
        attempted_rules: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        tag_name = (step.get("tagName") or step.get("rootTagFromHtml") or "").strip()

        failed_rule_xpaths = self._extract_failed_rule_xpaths(attempted_rules)

        payload = {
            "operation": self._clean_scalar(step.get("operation"), max_len=100),
            "tagName": self._clean_scalar(tag_name, max_len=100),
            "label": self._clean_scalar(step.get("label"), max_len=300),
            "text": self._clean_scalar(step.get("text"), max_len=500),
            "outerHTML": self._clean_scalar(step.get("outerHTML"), max_len=2500),
            "failedRuleXPaths": failed_rule_xpaths[:5],
        }

        # Remove empty values to keep payload minimal
        return {k: v for k, v in payload.items() if self._has_value(v)}

    def _extract_failed_rule_xpaths(
        self,
        attempted_rules: List[Dict[str, Any]],
    ) -> List[str]:
        xpaths: List[str] = []
        seen = set()

        for attempt in attempted_rules:
            if not isinstance(attempt, dict):
                continue

            xpath = attempt.get("xpath")
            validation = attempt.get("validation") or {}

            if not isinstance(xpath, str):
                continue

            xpath = xpath.strip()
            if not xpath:
                continue

            if validation.get("is_valid") is True:
                continue

            if xpath not in seen:
                xpaths.append(xpath)
                seen.add(xpath)

        return xpaths

    def _clean_scalar(self, value: Any, max_len: int) -> Optional[str]:
        if value is None:
            return None

        text = str(value).strip()
        if not text:
            return None

        if len(text) > max_len:
            return text[:max_len]

        return text

    def _has_value(self, value: Any) -> bool:
        if value is None:
            return False
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, list):
            return len(value) > 0
        return True

    def _parse_llm_json_content(self, content: str) -> Dict[str, Any]:
        if not content or not str(content).strip():
            raise ValueError("Empty LLM response content")

        text = str(content).strip()

        fenced_match = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
        if fenced_match:
            text = fenced_match.group(1).strip()

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                return json.loads(text[start:end + 1])
            raise

    def _extract_llm_candidate_xpaths(self, parsed_content: Dict[str, Any]) -> List[str]:
        candidates: List[str] = []

        primary_xpath = parsed_content.get("primary_xpath")
        if isinstance(primary_xpath, str) and primary_xpath.strip():
            candidates.append(primary_xpath.strip())

        alternate_xpaths = parsed_content.get("alternate_xpaths", [])
        if isinstance(alternate_xpaths, list):
            for xpath in alternate_xpaths:
                if isinstance(xpath, str) and xpath.strip():
                    candidates.append(xpath.strip())

        unique_candidates: List[str] = []
        seen = set()
        for xpath in candidates:
            if xpath not in seen:
                unique_candidates.append(xpath)
                seen.add(xpath)

        return unique_candidates

    def _get_steps_path(self, test_name: str) -> Path:
        return self.artifacts_base_path / test_name / "steps.json"