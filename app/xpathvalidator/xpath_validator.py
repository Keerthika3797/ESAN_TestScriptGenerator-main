from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from lxml import etree, html


class XPathValidator:
    def __init__(self, artifacts_base_path: str | Path):
        self.artifacts_base_path = Path(artifacts_base_path)

    def validate(self, xpath: str, step: dict, test_name: str) -> Dict[str, Any]:
        try:
            dom_candidates = self._resolve_candidate_dom_paths(step, test_name)

            if not dom_candidates:
                return {
                    "is_valid": False,
                    "match_count": 0,
                    "reason": "DOM file could not be resolved",
                    "dom_path": None,
                }

            last_result: Optional[Dict[str, Any]] = None

            for index, dom_path in enumerate(dom_candidates):
                if not dom_path.exists():
                    last_result = {
                        "is_valid": False,
                        "match_count": 0,
                        "reason": f"DOM file not found: {dom_path}",
                        "matched_tag": None,
                        "expected_tag": (step.get("tagName") or step.get("rootTagFromHtml") or "").strip().lower(),
                        "dom_path": str(dom_path),
                        "used_fallback_dom": index > 0,
                    }
                    continue

                result = self._validate_on_dom(xpath, step, dom_path)

                if result.get("is_valid"):
                    if index > 0:
                        result["reason"] = (
                            f"{result['reason']} (validated using fallback DOM: {dom_path.name})"
                        )
                        result["used_fallback_dom"] = True
                    else:
                        result["used_fallback_dom"] = False
                    return result

                result["used_fallback_dom"] = index > 0
                last_result = result

            return last_result or {
                "is_valid": False,
                "match_count": 0,
                "reason": "Validation failed",
                "dom_path": None,
            }

        except etree.XPathEvalError as exc:
            return {
                "is_valid": False,
                "match_count": 0,
                "reason": f"Invalid XPath expression: {exc}",
                "dom_path": None,
            }
        except Exception as exc:
            return {
                "is_valid": False,
                "match_count": 0,
                "reason": f"Validation error: {exc}",
                "dom_path": None,
            }

    def _validate_on_dom(self, xpath: str, step: dict, dom_path: Path) -> Dict[str, Any]:
        document = self._load_dom(dom_path)
        matches = document.xpath(xpath)

        if not isinstance(matches, list):
            matches = [matches]

        element_matches = [m for m in matches if hasattr(m, "tag")]
        match_count = len(element_matches)

        expected_tag = (
            step.get("tagName")
            or step.get("rootTagFromHtml")
            or ""
        ).strip().lower()

        matched_tag = None
        tag_match = False

        if match_count == 1:
            matched_tag = str(element_matches[0].tag).lower()
            tag_match = self._is_tag_compatible(expected_tag, matched_tag)

        if match_count == 1 and tag_match:
            return {
                "is_valid": True,
                "match_count": 1,
                "reason": "Unique tag-compatible match found",
                "matched_tag": matched_tag,
                "expected_tag": expected_tag,
                "dom_path": str(dom_path),
            }

        if match_count == 1 and not expected_tag:
            return {
                "is_valid": True,
                "match_count": 1,
                "reason": "Unique match found",
                "matched_tag": matched_tag,
                "expected_tag": expected_tag,
                "dom_path": str(dom_path),
            }

        if match_count == 0:
            return {
                "is_valid": False,
                "match_count": 0,
                "reason": "XPath returned no matching elements",
                "matched_tag": None,
                "expected_tag": expected_tag,
                "dom_path": str(dom_path),
            }

        if match_count > 1:
            return {
                "is_valid": False,
                "match_count": match_count,
                "reason": f"XPath returned multiple matches: {match_count}",
                "matched_tag": None,
                "expected_tag": expected_tag,
                "dom_path": str(dom_path),
            }

        return {
            "is_valid": False,
            "match_count": match_count,
            "reason": "XPath did not produce a valid unique element match",
            "matched_tag": matched_tag,
            "expected_tag": expected_tag,
            "dom_path": str(dom_path),
        }

    def _resolve_candidate_dom_paths(self, step: dict, test_name: str, lookback: int = 3) -> List[Path]:
        primary_dom = self._resolve_dom_path(step, test_name)
        if not primary_dom:
            return []

        candidates: List[Path] = [primary_dom]

        # For every failed/no-match possibility, try previous DOMs in sequence
        for path in self._get_previous_dom_by_filename(primary_dom, lookback):
            if path not in candidates:
                candidates.append(path)

        return candidates

    def _resolve_dom_path(self, step: dict, test_name: str) -> Optional[Path]:
        dom_file = step.get("domFile")
        if not dom_file:
            return None

        return self.artifacts_base_path / test_name / dom_file

    def _get_previous_dom_by_filename(self, current_dom_path: Path, lookback: int = 3) -> List[Path]:
        match = re.search(r"dom_(\d+)\.html$", current_dom_path.name, re.IGNORECASE)
        if not match:
            return []

        current_no = int(match.group(1))
        dom_dir = current_dom_path.parent
        fallback_paths: List[Path] = []

        for prev_no in range(current_no - 1, max(current_no - lookback - 1, 0), -1):
            candidate = dom_dir / f"dom_{prev_no:04d}.html"
            if candidate.exists():
                fallback_paths.append(candidate)

        return fallback_paths

    def _load_dom(self, dom_path: Path):
        content = dom_path.read_text(encoding="utf-8", errors="ignore")
        return html.fromstring(content)

    def _is_tag_compatible(self, expected_tag: str, matched_tag: str) -> bool:
        expected_tag = (expected_tag or "").strip().lower()
        matched_tag = (matched_tag or "").strip().lower()

        if not expected_tag:
            return True

        if expected_tag == matched_tag:
            return True

        if expected_tag == "svg" and matched_tag.endswith("svg"):
            return True

        return False