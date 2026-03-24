"""Agentic workflow for generating Playwright test scripts aligned with framework standards."""

from __future__ import annotations

import json
import os
import re
import posixpath
from collections import Counter
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any, Set
import ast

# Defensive optional imports: keyword-inspect and other non-LLM endpoints should not 500
# just because langchain or langchain-openai isn't installed in a minimal environment.
try:  # pragma: no cover - import guards
    from langchain.prompts import PromptTemplate  # type: ignore
except ImportError:  # Lightweight fallback with compatible .format()
    class PromptTemplate:  # type: ignore
        def __init__(self, input_variables, template: str):
            self.input_variables = input_variables
            self.template = template

        def format(self, **kwargs) -> str:
            return self.template.format(**kwargs)

"""Agent responsible for generating previews and deterministic script payloads.

Key reliability adjustments (Oct/Nov 2025):
 - Use package-relative imports so FastAPI app import context doesn't break.
 - All LLM calls go through the VS Code Copilot bridge (llm_client_copilot.CopilotClient).
 - Wrap LLM invocations; return explicit sentinel messages when unavailable.
"""

# from .orchestrator import TestScriptOrchestrator  # Removed - unused file
from ..core.git_utils import push_to_git
from ..core.mcp_client import get_microsoft_docs_mcp, get_github_mcp, get_filesystem_mcp


def _strip_code_fences(text: str) -> str:
    if not text:
        return ""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*", "", cleaned, flags=re.MULTILINE)
        cleaned = re.sub(r"```$", "", cleaned, flags=re.MULTILINE)
    return cleaned.strip()


def _slugify(value: str, default: str = "scenario") -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower())
    value = re.sub(r"-+", "-", value).strip("-")
    return value or default


def _to_camel_case(value: str) -> str:
    if not value:
        return ""
    cleaned = re.sub(r"['\"_]+", " ", str(value))
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    if not cleaned:
        return ""
    # Remove leading numbers to ensure valid identifier
    cleaned = re.sub(r"^[0-9]+", "", cleaned).strip()
    if not cleaned:
        return "Generated"
    # Convert to camelCase
    result = re.sub(r"[^a-z0-9]+(.)?", lambda m: m.group(1).upper() if m.group(1) else "", cleaned)
    # Ensure result doesn't start with a number (safety check)
    if result and result[0].isdigit():
        result = "Test" + result
    return result or "Generated"


def _urls_match(url1: str, url2: str) -> bool:
    """Compare two URLs ignoring query parameters and fragments."""
    from urllib.parse import urlparse
    
    if not url1 or not url2:
        return False
    
    parsed1 = urlparse(url1)
    parsed2 = urlparse(url2)
    
    # Compare scheme, netloc, and path (ignore query and fragment)
    return (parsed1.scheme == parsed2.scheme and 
            parsed1.netloc == parsed2.netloc and 
            parsed1.path == parsed2.path)


def _group_steps_by_page_title(steps: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Group steps by their pageTitle for page-based file organization."""
    grouped = {}
    for step in steps:
        page_title = step.get('pageTitle') or step.get('page_title') or 'Unknown'
        if page_title not in grouped:
            grouped[page_title] = []
        grouped[page_title].append(step)
    return grouped


def _scan_existing_pages(framework: "FrameworkProfile") -> List[str]:
    """Scan the framework's pages directory for existing page files."""
    if not framework.pages_dir or not framework.pages_dir.exists():
        return []
    
    existing_pages = []
    for file_path in framework.pages_dir.glob("*.ts"):
        page_name = file_path.stem
        existing_pages.append(page_name)
    
    return existing_pages


def _scan_existing_locators(framework: "FrameworkProfile") -> List[str]:
    """Scan the framework's locators directory for existing locator files."""
    if not framework.locators_dir or not framework.locators_dir.exists():
        return []
    
    existing_locators = []
    for file_path in framework.locators_dir.glob("*.ts"):
        locator_name = file_path.stem
        existing_locators.append(locator_name)
    
    return existing_locators


def _get_login_home_urls(framework: "FrameworkProfile") -> Dict[str, str]:
    """Extract URLs from existing login and home page files."""
    urls = {}
    
    if not framework.pages_dir or not framework.pages_dir.exists():
        return urls
    
    # Check for login page
    login_path = framework.pages_dir / "login.page.ts"
    if login_path.exists():
        try:
            content = login_path.read_text(encoding='utf-8')
            match = re.search(r"page\.goto\(['\"]([^'\"]+)['\"]", content)
            if match:
                urls['login'] = match.group(1)
        except Exception as e:
            logger.warning(f"Failed to read login page URL: {e}")
    
    # Check for home page
    home_path = framework.pages_dir / "home.page.ts"
    if home_path.exists():
        try:
            content = home_path.read_text(encoding='utf-8')
            match = re.search(r"page\.goto\(['\"]([^'\"]+)['\"]", content)
            if match:
                urls['home'] = match.group(1)
        except Exception as e:
            logger.warning(f"Failed to read home page URL: {e}")
    
    return urls


def _normalize_selector(selector: str) -> str:
    if not selector:
        return ""
    raw = str(selector).strip()
    
    # Check if it's a CSS selector with structural information (>, nth-child, etc.)
    # If so, preserve it as-is rather than simplifying to just an ID
    has_structure = any(marker in raw for marker in [' > ', ':nth-child(', ':nth-of-type(', ' + ', ' ~ '])
    
    # Only extract ID if there's no structural CSS and selector is just a simple ID reference
    hash_index = raw.find("#")
    if hash_index != -1 and not has_structure:
        fragment = raw[hash_index + 1 :]
        cut_index = re.search(r'[ \t\r\n>+~,.\[]', fragment)
        if cut_index:
            fragment = fragment[: cut_index.start()]
        fragment = fragment.strip()
        if fragment:
            escaped = fragment.replace('"', r"\"")
            return f'xpath=//*[@id="{escaped}"]'
    
    # Preserve CSS selectors with structure; just normalize whitespace
    normalized = re.sub(r"\|[a-zA-Z][\w-]*", "", raw)
    normalized = re.sub(r"\s+", " ", normalized)
    normalized = re.sub(r"\s*([>+~,])\s*", r"\1", normalized)
    normalized = normalized.strip()
    return normalized


def _extract_data_value(step: Dict[str, Any]) -> str:
    data = step.get("data")
    if isinstance(data, str):
        trimmed = data.strip()
        if not trimmed:
            return ""
        if ":" in trimmed:
            key, value = trimmed.split(":", 1)
            return value.strip()
        return trimmed
    return ""


def _extract_data_key(step: Dict[str, Any]) -> str:
    # Check if step has applyDataKeys from code generation (first candidate is the Excel column name)
    apply_data_keys = step.get("applyDataKeys")
    if apply_data_keys and isinstance(apply_data_keys, list) and len(apply_data_keys) > 0:
        return apply_data_keys[0]  # Return first candidate (Excel column name)
    
    # Fallback to original logic for backward compatibility
    data = step.get("data")
    if isinstance(data, str) and ":" in data:
        key, _ = data.split(":", 1)
        return key.strip()
    
    navigation = step.get("navigation")
    if isinstance(navigation, str):
        text = navigation.strip()
        
        # Clean up common prefixes and suffixes from recorded action text
        # Remove table/form prefixes like "Purchtable", "Inventtable", etc.
        text = re.sub(r'^[A-Z][a-z]+table\s+', '', text, flags=re.IGNORECASE)
        text = re.sub(r'^[A-Z][a-z]+form\s+', '', text, flags=re.IGNORECASE)
        
        # Remove "Field" suffix
        text = re.sub(r'\s+Field$', '', text, flags=re.IGNORECASE)
        
        # Extract meaningful field name from "Enter X" pattern
        match = re.search(r"enter\s+([a-z0-9 _-]+)", text, re.IGNORECASE)
        if match:
            return match.group(1).strip()
        
        # Return cleaned text
        return text.strip()
    
    return ""


# Known Workday ghost/bubbled event data-automation-ids.
# These are inner elements that fire a second click when their parent is clicked.
# They should NEVER be used as locators or test steps.
_WORKDAY_GHOST_AUTOMATION_IDS: set = {
    "radioBtn",          # inner radio inside promptLeafNode list rows
    "checkboxField",     # inner checkbox bubble inside grid rows
    "icon",              # icon inside button - fires secondary event
    "cnvs-radio",        # Canvas kit radio variant
}

# Container elements that fire a click event BEFORE the intended child click (<500ms).
# e.g. clicking "Career" in a worker profile nav fires on the whole menuList first.
_WORKDAY_CONTAINER_GHOST_IDS: set = {
    "menuList",          # Worker profile nav UL fires before specific menuItem child click
}

# data-automation-id values that are UNSTABLE or too GENERIC to use as locators.
# These are either dynamic (contain '$') or repeat across many elements on the same page.
# When one of these is detected, the selector falls through to byRole/byText/aria-label.
_UNSTABLE_AUTOMATION_IDS: set = {
    "internalLink",                  # Every navigation anchor in Workday
    "menuItem",                      # Every item in worker profile / nav menus
    "promptLeafNode",                # Every row in multi-select dropdown lists
    "menuList",                      # Parent UL container of menu items
    "icon",                          # SVG icon wrappers inside buttons
    "radioBtn",                      # Inner radio inside promptLeafNode
    "checkboxField",                 # Inner checkbox inside grid rows
    "pex-quick-actions-button",      # All quick-action buttons on Home page
    "workerProfileMenuItemWrapper",  # Worker profile tab wrappers
    "workerProfileMenuItemLabel",    # Worker profile tab label spans
    "searchInputSearchIcon",         # Search icon container (no text, not addressable)
}  # IDs containing '$' are also treated as unstable (dynamic session keys)


def _is_ghost_event(
    step: Dict[str, Any],
    prev_step: Optional[Dict[str, Any]] = None,
    next_step: Optional[Dict[str, Any]] = None,
) -> bool:
    """Detect Workday ghost/bubbled events that should be dropped.

    Three ghost patterns are detected:

    Pattern A - tabindex=-1 + known ghost data-automation-id:
      Inner radio/checkbox/icon element (e.g. radioBtn) receives a bubbled click
      from its outer container. Signals: tabindex=-1 AND known id AND empty visibleText.

    Pattern B - No playwright selectors + empty visibleText + within 500ms:
      Inner SVG wrappers or icon divs that Playwright cannot address. These fire
      as bubble events from the real parent click within 500ms on same URL.

    Pattern C - Parent container fires before intended child click:
      e.g. clicking a menuItem causes the parent menuList UL to fire first within
      500ms. Detected when a known container id fires and the NEXT step is within
      500ms on the same URL.

    IMPORTANT: Only 'click' actions can be ghost events.
    'input', 'navigate', 'select' etc. are ALWAYS real user actions - even when
    visibleText is empty (form fields do not expose entered text as visibleText).
    """
    import re as _re

    # Guard: only click actions can be ghost events
    action = str(step.get("action") or "").strip().lower()
    if action != "click":
        return False

    element = step.get("element") or {}
    html = str(element.get("html") or "") if isinstance(element, dict) else ""
    if not html:
        return False

    visible_text = str(step.get("visibleText") or "").strip()

    def _within_ms(s1: Dict, s2: Dict, ms: int = 500) -> bool:
        """True if s1 and s2 are on the same pageUrl and within *ms* milliseconds."""
        try:
            return (
                abs(int(s1.get("timestamp") or 0) - int(s2.get("timestamp") or 0)) < ms
                and str(s1.get("pageUrl") or "") == str(s2.get("pageUrl") or "")
            )
        except (TypeError, ValueError):
            return False

    # --- Pattern A: tabindex=-1 + known ghost data-automation-id ---
    # e.g. <input type="radio" data-automation-id="radioBtn" tabindex="-1">
    if not visible_text:
        if 'tabindex="-1"' in html or "tabindex='-1'" in html:
            m = _re.search(r'data-automation-id=["\']([^"\']+)["\']', html)
            if m and m.group(1) in _WORKDAY_GHOST_AUTOMATION_IDS:
                return True

    # --- Pattern B: Inner container Playwright cannot address, fired within 500ms ---
    # e.g. <div class="wdappchrome-z"><svg ...></div>  (no data-automation-id, no selectors)
    if not visible_text:
        playwright_selectors = (element.get("selector") or {}).get("playwright") or {}
        if not playwright_selectors and prev_step and _within_ms(prev_step, step):
            return True  # Playwright cannot address -> not user-interactive; bubbled from parent

    # --- Pattern C: Parent container fires before intended child click ---
    # e.g. menuList UL fires 226ms before the specific Career menuItem click
    m_c = _re.search(r'data-automation-id=["\']([^"\']+)["\']', html)
    if m_c and m_c.group(1) in _WORKDAY_CONTAINER_GHOST_IDS:
        if next_step and _within_ms(step, next_step):
            return True

    return False


def _step_signature(step: Dict[str, Any]) -> str:
    action = (step.get("action") or "").strip().lower()
    navigation = (step.get("navigation") or "").strip().lower()
    data = (step.get("data") or "").strip().lower()
    # Include step number to distinguish duplicate actions
    step_num = step.get("step", "")
    return f"{step_num}|{action}|{navigation}|{data}"


def _extract_preview_signatures(preview: str) -> Optional[Set[str]]:
    if not preview:
        return None
    signatures: Set[str] = set()
    parsed_count = 0
    for raw_line in preview.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Extract step number
        step_num = ""
        if line[0].isdigit():
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[0].rstrip('.').isdigit():
                step_num = parts[0].rstrip('.')
                line = parts[1].strip()
        if '|' not in line:
            continue
        segments = [segment.strip().lower() for segment in line.split("|")]
        if not segments:
            continue
        action = segments[0]
        navigation = segments[1] if len(segments) > 1 else ""
        data_value = ""
        for segment in segments[2:]:
            if segment.startswith("data:"):
                data_value = segment.split(":", 1)[1].strip()
        # Include step number in signature
        signature = f"{step_num}|{action}|{navigation}|{data_value}"
        signatures.add(signature)
        parsed_count += 1
    if parsed_count < 1:
        return None
    return signatures


def _normalize_for_match(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip().lower())
    cleaned = cleaned.replace("'", "").replace('"', "")
    return cleaned


def _extract_preview_phrases(preview: str) -> Set[str]:
    """Collect normalized action/navigation phrases from the preview list.

    The preview format is expected to be pipe-separated columns like:
      Action | Navigation | Data: ... | Expected: ...
    We capture the first two segments (action, navigation) when present; otherwise, we use the whole line.
    """
    phrases: Set[str] = set()
    if not preview:
        return phrases
    for raw_line in preview.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Strip leading numbering like "19. "
        if line and line[0].isdigit():
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[0][:-1].isdigit() if parts[0].endswith('.') else parts[0].isdigit():
                line = parts[1].strip()
        if "|" in line:
            segments = [seg.strip() for seg in line.split("|")]
            if segments:
                phrases.add(_normalize_for_match(segments[0]))
            if len(segments) > 1:
                phrases.add(_normalize_for_match(segments[1]))
        else:
            phrases.add(_normalize_for_match(line))
    return {p for p in phrases if p}


def _relative_import(from_path: Path, to_path: Path) -> str:
    rel = os.path.relpath(to_path, start=from_path.parent)
    rel_posix = posixpath.normpath(rel.replace("\\", "/"))
    if not rel_posix.startswith("."):
        rel_posix = f"./{rel_posix}"
    return rel_posix


@dataclass
class FrameworkProfile:
    root: Path
    locators_dir: Optional[Path] = None
    pages_dir: Optional[Path] = None
    tests_dir: Optional[Path] = None
    additional_dirs: Dict[str, Path] = field(default_factory=dict)

    @classmethod
    def from_root(cls, root_path: str | Path) -> "FrameworkProfile":
        root = Path(root_path).expanduser().resolve()
        if not root.exists():
            raise FileNotFoundError(f"Framework repo not found: {root}")

        def find_dir(candidates: List[str]) -> Optional[Path]:
            for name in candidates:
                candidate = root / name
                if candidate.exists() and candidate.is_dir():
                    return candidate
            return None

        locators = find_dir(["locators", "locator", "selectors"])
        pages = find_dir(["pages", "page", "pageObjects", "page_objects", "src/pages"])
        tests = find_dir(["tests", "specs", "test", "e2e", "src/tests"])

        additional = {}
        for name in ["fixtures", "data", "util", "utils", "support"]:
            candidate = root / name
            if candidate.exists() and candidate.is_dir():
                additional[name] = candidate

        return cls(root=root, locators_dir=locators, pages_dir=pages, tests_dir=tests, additional_dirs=additional)

    def sample_snippet(self, directory: Optional[Path], limit_files: int = 2, max_chars: int = 1200) -> str:
        if not directory or not directory.exists():
            return ""

        snippets: List[str] = []
        for path in sorted(directory.glob("**/*.ts"))[:limit_files]:
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            rel = path.relative_to(self.root)
            snippets.append(f"// {rel}\n{content}")
            if sum(len(s) for s in snippets) > max_chars:
                break
        combined = "\n\n".join(snippets)
        return combined[:max_chars]

    def summary(self) -> str:
        parts = [f"Root: {self.root}"]
        if self.locators_dir:
            parts.append(f"Locators dir: {self.locators_dir.relative_to(self.root)}")
        if self.pages_dir:
            parts.append(f"Pages dir: {self.pages_dir.relative_to(self.root)}")
        if self.tests_dir:
            parts.append(f"Tests dir: {self.tests_dir.relative_to(self.root)}")
        if self.additional_dirs:
            parts.append("Additional dirs: " + ", ".join(name for name in self.additional_dirs))
        return " | ".join(parts)


logger = logging.getLogger(__name__)


class AgenticScriptAgent:
    def __init__(self):
        # Lazy-initialize LLM to avoid failures in endpoints that don't require it (e.g., keyword-inspect)
        self.llm = None  # type: ignore[assignment]
        # MCP clients for enhanced context
        self.microsoft_docs_mcp = get_microsoft_docs_mcp()
        self.github_mcp = get_github_mcp()
        self.filesystem_mcp = get_filesystem_mcp()
        # Prompt is loaded from generator/COMPLETE_SYSTEM_PROMPT.md file
    def _ensure_llm(self):
        """Instantiate the Copilot LLM client only when needed (preview/refine)."""
        if self.llm is None:
            copilot_url = os.getenv("COPILOT_BRIDGE_URL", "http://localhost:3030")
            try:
                from ..core.llm_client_copilot import CopilotClient
                self.llm = CopilotClient(temperature=0.2)
                logger.info("✓ Using Copilot bridge at %s", copilot_url)
            except Exception as e:
                raise RuntimeError(
                    f"Copilot bridge unavailable at {copilot_url}: {e}\n"
                    "Ensure vscode-copilot-bridge is running and COPILOT_BRIDGE_URL is set."
                ) from e
        return self.llm

    def gather_context(self, scenario: str) -> Dict[str, Any]:
        # Orchestrator removed - context gathering now done via vector DB only
        # try:
        #     existing_script, recorder_flow, ui_crawl, test_case, structure, enriched_steps = (
        #         self.orchestrator.generate_script(scenario)
        #     )
        # except Exception as exc:
        #     # Don't let context gathering break endpoints that can work with vector/FS only
        #     logger.warning("orchestrator.generate_script failed for scenario '%s': %s", scenario, exc)
        existing_script, recorder_flow, ui_crawl, test_case, structure, enriched_steps = (
            None, None, None, None, None, None
        )

        enriched_text = json.dumps(enriched_steps, indent=2) if enriched_steps else ""
        existing_excerpt = ""
        if existing_script and existing_script.get("content"):
            existing_excerpt = str(existing_script["content"])[:1200]

        vector_steps = self._collect_vector_flow_steps(scenario)
        vector_flow_name = vector_steps[0].get("flow_name") if vector_steps else ""
        vector_flow_slug = vector_steps[0].get("flow_slug") if vector_steps else ""
        if vector_steps:
            enriched_text = self._format_steps_for_prompt(vector_steps)

        return {
            "enriched_steps": enriched_text,
            "existing_script_excerpt": existing_excerpt,
            "vector_steps": vector_steps,
            "artifacts": {
                "existing_script": existing_script,
                "recorder_flow": recorder_flow,
                "ui_crawl": ui_crawl,
                "test_case": test_case,
                "structure": structure,
            },
            "flow_available": bool(recorder_flow) or bool(vector_steps),
            "vector_flow": {
                "flow_name": vector_flow_name,
                "flow_slug": vector_flow_slug,
            } if vector_flow_name or vector_flow_slug else None,
        }

    def generate_preview(self, scenario: str, framework: FrameworkProfile, context: Dict[str, Any]) -> str:
        logger.info(f"[Preview] Starting preview generation for scenario: {scenario}")
        
        enriched = context.get("enriched_steps", "").strip()
        vector_steps = context.get("vector_steps") or []
        
        if not enriched and not vector_steps:
            logger.warning("[Preview] No contextual steps found - returning INSUFFICIENT_CONTEXT")
            return (
                "INSUFFICIENT_CONTEXT: No recorder or vector-backed steps found. "
                "Please record the scenario or ingest relevant docs before generating a preview."
            )
        
        # Return formatted steps directly (no LLM needed for preview)
        if vector_steps:
            logger.info(f"[Preview] Returning {len(vector_steps)} vector steps")
            return self._format_steps_for_prompt(vector_steps)
        
        return enriched

    def refine_preview(
        self,
        scenario: str,
        framework: FrameworkProfile,
        previous_preview: str,
        feedback: str,
        context: Dict[str, Any],
    ) -> str:
        # Refine is not needed - just return previous preview
        # User can manually edit the preview in the UI
        return previous_preview

    @staticmethod
    def _scenario_variants(scenario: str) -> Tuple[List[str], List[str]]:
        """Derive likely flow names and slugs from a free-form scenario request."""
        raw = (scenario or "").strip()
        if not raw:
            return [], []

        variants: List[str] = []
        seen_lower: set[str] = set()

        def _add_variant(text: str) -> None:
            cleaned = (text or "").strip(" -:,\n\t")
            if not cleaned:
                return
            lowered = cleaned.lower()
            if lowered not in seen_lower:
                seen_lower.add(lowered)
                variants.append(cleaned)

        _add_variant(raw)

        prefixes = [
            "generate automation script for",
            "generate test script for",
            "create automation script for",
            "create test script for",
            "automation script for",
            "automation scripts for",
            "automation for",
            "test scripts for",
            "test script for",
            "test cases for",
            "test case for",
            "script for",
            "scripts for",
        ]

        working = raw
        lowered = working.lower()
        for prefix in sorted(prefixes, key=len, reverse=True):
            if lowered.startswith(prefix):
                working = working[len(prefix) :].strip(" -:,\n\t")
                _add_variant(working)
                lowered = working.lower()
                break

        cleanup_patterns = [
            r"\bfrom\s+refined\s+recorder\s+flow\b",
            r"\bfrom\s+refined\s+flow\b",
            r"\bfrom\s+recorder\s+flow\b",
            r"\brefined\s+recorder\s+flow\b",
            r"\brefined\s+flow\b",
            r"\brecorder\s+flow\b",
            r"\bagentic\s+flow\b",
        ]
        cleaned = working
        for pattern in cleanup_patterns:
            cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE).strip(" -:,\n\t")

        trailing_suffixes = [
            " ui",
            " flow",
            " flows",
            " scenario",
            " test",
            " script",
        ]
        lower_cleaned = cleaned.lower()
        for suffix in trailing_suffixes:
            if lower_cleaned.endswith(suffix):
                cleaned = cleaned[: -len(suffix)].strip(" -:,\n\t")
                lower_cleaned = cleaned.lower()
                break

        _add_variant(cleaned)

        # Include a variant with the last segment after "for" if any text remains noisy.
        if " for " in raw.lower():
            tail = raw.lower().split(" for ", 1)[-1]
            _add_variant(tail)

        slug_variants: List[str] = []
        seen_slugs: set[str] = set()
        for text in variants:
            slug = _slugify(text)
            if slug and slug not in seen_slugs:
                slug_variants.append(slug)
                seen_slugs.add(slug)

        return variants, slug_variants

    @staticmethod
    def _select_best_slug(slug_hits: Counter, preferred_slugs: List[str]) -> Optional[str]:
        if not slug_hits:
            return None
        preferred_lower = [s.lower() for s in preferred_slugs]

        def _score(slug: str) -> Tuple[int, int]:
            try:
                idx = preferred_lower.index(slug.lower())
            except ValueError:
                idx = len(preferred_lower)
            return slug_hits[slug], -idx

        best = max(slug_hits, key=_score)
        return best if slug_hits[best] > 0 else None

    def _steps_from_vector_docs(
        self,
        docs: List[Dict[str, Any]],
        default_flow_slug: Optional[str] = None,
    ) -> List[Dict[str, str]]:
        steps_map: Dict[int, Dict[str, str]] = {}
        resolved_name: Optional[str] = None
        resolved_slug = _slugify(default_flow_slug) if default_flow_slug else None
        resolved_original_url: Optional[str] = None
        for entry in docs or []:
            meta = (entry or {}).get("metadata") or {}
            record_kind = str(meta.get("record_kind") or "").lower()
            if record_kind and record_kind != "step":
                continue
            content = self._parse_content_snapshot(entry.get("content") or "")
            payload = content.get("payload") if isinstance(content, dict) else {}
            step_index = meta.get("step_index") or (payload or {}).get("step_index")
            try:
                step_no = int(step_index)
            except (TypeError, ValueError):
                continue
            action = (meta.get("action") or (payload or {}).get("action") or "").strip()
            navigation = (meta.get("navigation") or (payload or {}).get("navigation") or "").strip()
            data_val = (meta.get("data") or (payload or {}).get("data") or "").strip()
            expected = (meta.get("expected") or (payload or {}).get("expected") or "").strip()
            # Do not drop steps without action/navigation; preserve numbering for preview continuity
            flow_slug = meta.get("flow_slug") or (payload or {}).get("flow_slug") or resolved_slug or ""
            flow_name = meta.get("flow_name") or (payload or {}).get("flow") or resolved_name or ""
            original_url = meta.get("original_url") or (payload or {}).get("original_url") or resolved_original_url or ""
            resolved_name = flow_name or resolved_name
            resolved_slug = _slugify(flow_slug) if flow_slug else resolved_slug
            resolved_original_url = original_url or resolved_original_url
            locator_info = (payload or {}).get("locators") or {}
            element_info = (payload or {}).get("element") or {}
            steps_map[step_no] = {
                "step": step_no,
                "action": action,
                "navigation": navigation,
                "data": data_val,
                "expected": expected,
                "flow_name": flow_name,
                "flow_slug": resolved_slug,
                "locators": locator_info,
                "element": element_info,
                "original_url": resolved_original_url or "",
            }
        return [steps_map[idx] for idx in sorted(steps_map)]

    def _load_refined_flow_from_disk(
        self,
        slug_candidates: List[str],
        name_candidates: List[str],
    ) -> List[Dict[str, str]]:
        # generated_flows is in app/, not app/generators/
        generated_dir = Path(__file__).resolve().parent.parent / "generated_flows"
        logger.info(f"[Disk Load] Generated flows directory: {generated_dir}")
        logger.info(f"[Disk Load] Directory exists: {generated_dir.exists()}")
        if not generated_dir.exists():
            logger.warning(f"[Disk Load] generated_flows directory does not exist: {generated_dir}")
            return []
        
        logger.info(f"[Disk Load] Searching for flow with slug_candidates={slug_candidates}, name_candidates={name_candidates}")
        
        slug_lower = [s.lower() for s in slug_candidates if s]
        name_lower = [n.lower() for n in name_candidates if n]
        try:
            candidates = sorted(
                generated_dir.glob("*.refined.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            logger.info(f"[Disk Load] Found {len(candidates)} .refined.json files")
        except Exception as e:
            logger.error(f"[Disk Load] Failed to glob files: {e}")
            return []
        
        for path in candidates:
            # Remove .refined suffix from stem for matching
            stem = path.stem
            if stem.endswith('.refined'):
                stem = stem[:-len('.refined')]
            stem_lower = stem.lower()
            logger.info(f"[Disk Load] Checking file: {path.name}, stem_lower: {stem_lower}")
            logger.debug(f"[Disk Load] Checking file: {path.name}")
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as e:
                logger.warning(f"[Disk Load] Failed to parse {path.name}: {e}")
                continue
            
            flow_name = str(data.get("flow_name") or path.stem)
            flow_slug = _slugify(flow_name)
            
            logger.info(f"[Disk Load]   File: {path.name} -> flow_name={flow_name}, flow_slug={flow_slug}")
            logger.info(f"[Disk Load]   Comparing: flow_slug.lower()={flow_slug.lower()} against slug_lower={slug_lower}")
            logger.debug(f"[Disk Load]   File: {path.name} -> flow_name='{flow_name}', flow_slug='{flow_slug}'")
            
            # Check if this flow matches our search criteria
            matches = False
            if slug_lower and flow_slug.lower() in slug_lower:
                matches = True
                logger.info(f"[Disk Load]   ✓ Matched by flow_slug: {flow_slug}")
            elif any(slug in stem_lower for slug in slug_lower):
                matches = True
                logger.info(f"[Disk Load]   ✓ Matched by stem: {stem_lower}")
            elif name_lower and flow_name.lower() in name_lower:
                matches = True
                logger.info(f"[Disk Load]   ✓ Matched by flow_name: {flow_name}")
            
            if not matches:
                logger.debug(f"[Disk Load]   ✗ No match for {path.name}")
                continue
            
            steps = data.get("steps") or []
            # Extract original_url, startUrl, and pages metadata from top-level
            original_url = str(data.get("original_url") or "").strip()
            start_url = str(data.get("startUrl") or "").strip()  # From refined JSON metadata
            pages_metadata = data.get("pages") or {}
            
            # Build URL to page title mapping and pageId to page info mapping
            url_to_title = {}
            pageid_to_info = {}
            
            # Handle both dict and list formats for pages
            if isinstance(pages_metadata, dict):
                logger.info(f"[Disk Load] Processing pages dict with {len(pages_metadata)} entries")
                # Dictionary format: {page_id: {pageUrl, title, ...}}
                for page_id, page_meta in pages_metadata.items():
                    if isinstance(page_meta, dict):
                        page_url = page_meta.get("url") or page_meta.get("pageUrl") or ""
                        page_title = page_meta.get("title") or page_meta.get("pageTitle") or ""
                        logger.info(f"[Disk Load]   Page {page_id}: url={page_url[:50] if page_url else 'none'}, title={page_title}")
                        if page_url and page_title:
                            url_to_title[page_url] = page_title
                        if page_id:
                            pageid_to_info[page_id] = {"url": page_url, "title": page_title}
            elif isinstance(pages_metadata, list):
                logger.info(f"[Disk Load] Processing pages list with {len(pages_metadata)} entries")
                # List format: [{pageId, pageUrl, title, ...}]
                for page_meta in pages_metadata:
                    if isinstance(page_meta, dict):
                        page_url = page_meta.get("pageUrl") or page_meta.get("url") or ""
                        page_title = page_meta.get("pageTitle") or page_meta.get("title") or ""
                        page_id = page_meta.get("pageId") or ""
                        if page_url and page_title:
                            url_to_title[page_url] = page_title
                        if page_id:
                            pageid_to_info[page_id] = {"url": page_url, "title": page_title}
            
            logger.info(f"[Disk Load] Built mappings: {len(url_to_title)} URLs, {len(pageid_to_info)} page IDs")
            
            formatted: List[Dict[str, str]] = []
            for idx, step in enumerate(steps, start=1):
                step_no = step.get("step") or idx
                try:
                    step_no = int(step_no)
                except (TypeError, ValueError):
                    step_no = idx

                # --- Ghost event pre-filter ---
                prev_raw = steps[idx - 2] if idx >= 2 else None
                next_raw = steps[idx] if idx < len(steps) else None
                if _is_ghost_event(step, prev_raw, next_raw):
                    ghost_id = ""
                    el_html = str((step.get("element") or {}).get("html") or "")
                    import re as _re_g
                    m = _re_g.search(r'data-automation-id=["\']([^"\']+)["\']', el_html)
                    if m:
                        ghost_id = m.group(1)
                    pw = (step.get("element") or {}).get("selector", {}).get("playwright") or {}
                    pattern = (
                        "A:tabindex=-1+known-id" if ghost_id and 'tabindex="-1"' in el_html
                        else "B:no-playwright-selectors" if not pw
                        else "C:container-before-child"
                    )
                    logger.info(
                        f"[GhostFilter] Dropped step {step_no} — ghost event "
                        f"pattern={pattern}, data-automation-id='{ghost_id}', "
                        f"action={step.get('action')}, visibleText='{str(step.get('visibleText') or '')[:30]}'"
                    )
                    continue
                # --- End ghost filter ---

                action = str(step.get("action") or "").strip()
                
                # Extract navigation from element if not already set
                # First check for 'visibleText' field which is the actual field name in refined JSONs
                navigation = str(step.get("navigation") or step.get("visibleText") or "").strip()
                if not navigation:
                    # Try to get from visibleText or element selector
                    visible_text = str(step.get("visibleText") or "").strip()
                    if visible_text:
                        navigation = visible_text
                    else:
                        element = step.get("element") or {}
                        if isinstance(element, dict):
                            selector = element.get("selector", {})
                            playwright_sel = selector.get("playwright", {})
                            # Extract from getByLabel, getByPlaceholder, getByText, etc.
                            for key, value in playwright_sel.items():
                                if value and isinstance(value, str):
                                    match = re.search(r"['\"]([^'\"]+)['\"]", value)
                                    if match:
                                        navigation = match.group(1)
                                        break
                            
                            # Fallback: Parse HTML element to extract meaningful context
                            if not navigation:
                                html = element.get("html", "")
                                if html and isinstance(html, str):
                                    # Try to extract from common attributes (ordered by priority)
                                    # 1. value attribute (for buttons and inputs)
                                    value_match = re.search(r'value=["\']([^"\']+)["\']', html)
                                    if value_match and value_match.group(1).strip():
                                        navigation = value_match.group(1).strip()
                                    
                                    # 2. aria-label attribute
                                    if not navigation:
                                        aria_match = re.search(r'aria-label=["\']([^"\']+)["\']', html)
                                        if aria_match and aria_match.group(1).strip():
                                            navigation = aria_match.group(1).strip()
                                    
                                    # 3. placeholder attribute
                                    if not navigation:
                                        placeholder_match = re.search(r'placeholder=["\']([^"\']+)["\']', html)
                                        if placeholder_match and placeholder_match.group(1).strip():
                                            navigation = placeholder_match.group(1).strip()
                                    
                                    # 4. name attribute (for form fields like "username")
                                    if not navigation:
                                        name_match = re.search(r'name=["\']([^"\']+)["\']', html)
                                        if name_match and name_match.group(1).strip():
                                            name_val = name_match.group(1).strip()
                                            # Make it more readable: "username" -> "username field"
                                            if name_val and not name_val.endswith('field'):
                                                navigation = f"{name_val} field"
                                            else:
                                                navigation = name_val
                                    
                                    # 5. data-type attribute (like "save")
                                    if not navigation:
                                        data_type_match = re.search(r'data-type=["\']([^"\']+)["\']', html)
                                        if data_type_match and data_type_match.group(1).strip():
                                            navigation = data_type_match.group(1).strip()
                                    
                                    # 6. type attribute as last resort (like "submit", "button")
                                    if not navigation:
                                        type_match = re.search(r'type=["\']([^"\']+)["\']', html)
                                        if type_match and type_match.group(1).strip():
                                            type_val = type_match.group(1).strip()
                                            # Only use meaningful types
                                            if type_val in ["submit", "button", "reset"]:
                                                navigation = f"{type_val} button"
                                            elif type_val in ["text", "email", "password", "search", "tel", "url"]:
                                                navigation = f"{type_val} input"
                
                data_val = str(step.get("data") or "").strip()
                expected = str(step.get("expected") or "").strip()
                locators = step.get("locators") or {}
                if not isinstance(locators, dict):
                    locators = {}
                element = step.get("element") or {}
                if not isinstance(element, dict):
                    element = {}
                
                # Get page title from step directly, or map via pageId/URL
                # Steps from the recorder already have pageTitle field
                page_title = str(step.get("pageTitle") or "").strip()
                page_url = str(step.get("pageUrl") or "").strip()
                page_id = str(step.get("pageId") or "").strip()
                
                # Only use mapping if pageTitle is empty or "Unknown"
                if not page_title or page_title == "Unknown":
                    # Use pageId mapping if available
                    if page_id and page_id in pageid_to_info:
                        page_title = pageid_to_info[page_id]["title"]
                        if not page_url:
                            page_url = pageid_to_info[page_id]["url"]
                    else:
                        # Fallback to URL mapping
                        page_title = url_to_title.get(page_url) or "Unknown"
                
                # Preserve steps even if action/navigation are empty to avoid gaps in numbering
                formatted.append(
                    {
                        "step": step_no,
                        "action": action,
                        "navigation": navigation,
                        "data": data_val,
                        "expected": expected,
                        "flow_name": flow_name,
                        "flow_slug": flow_slug,
                        "locators": locators,
                        "element": element,
                        "original_url": original_url,
                        "startUrl": start_url,  # Include startUrl from metadata
                        "pageUrl": page_url,
                        "pageTitle": page_title,
                        # ── assertConfig: carry through review decisions from refined JSON ──
                        "assertConfig": step.get("assertConfig") or {},
                    }
                )
            if formatted:
                return sorted(formatted, key=lambda item: item["step"])
        return []

    def _collect_vector_flow_steps(self, scenario: str, top_k: int = 256) -> List[Dict[str, str]]:
        """Load flow steps from disk only - Vector DB completely removed"""
        logger.info(f"[Disk Only] Loading flow steps for scenario '{scenario}' from generated_flows/")
        name_variants, slug_variants = self._scenario_variants(scenario)
        logger.info(f"[Disk Only] Name variants: {name_variants}")
        logger.info(f"[Disk Only] Slug variants: {slug_variants}")
        
        # Load from disk only - no vector DB
        disk_steps = self._load_refined_flow_from_disk(slug_variants, name_variants)
        
        if disk_steps:
            logger.info(f"✓ Loaded {len(disk_steps)} steps from disk for scenario '{scenario}'")
            return disk_steps
        
        # No fallback to vector DB - just return empty
        logger.warning(f"✗ No flow found on disk for scenario '{scenario}'. Please record the flow first.")
        return []

    @staticmethod
    def _format_steps_for_prompt(steps: List[Dict[str, str]]) -> str:
        lines = []
        for item in steps:
            step_no = item.get("step")
            nav = item.get("navigation") or ""
            action = item.get("action") or ""
            data_val = item.get("data") or ""
            expected = item.get("expected") or ""
            # ── assertConfig annotations ──────────────────────────────────────
            cfg = item.get("assertConfig") or {}
            is_skip      = cfg.get("skipStep", False)
            is_assertion = cfg.get("isAssertion", False)
            td_key       = cfg.get("testDataKey", "")
            match_type   = cfg.get("matchType", "containsText")
            # ─────────────────────────────────────────────────────────────────
            parts = [part for part in [action, nav] if part]
            if data_val:
                parts.append(f"Data: {data_val}")
            if expected:
                parts.append(f"Expected: {expected}")
            # Decorate with review-decision badge
            if is_skip:
                parts.append("[SKIPPED]")
            elif is_assertion:
                key_hint = f" → TEST_DATA.{td_key}" if td_key else ""
                parts.append(f"[ASSERT:{match_type}{key_hint}]")
            if not parts:
                # Fallback to element/locator hints if available; otherwise a placeholder
                el = item.get("element") or {}
                loc = item.get("locators") or {}
                hint = ""
                try:
                    if isinstance(el, dict):
                        hint = el.get("name") or el.get("title") or ""
                    if not hint and isinstance(loc, dict):
                        hint = loc.get("name") or loc.get("title") or ""
                except Exception:
                    hint = ""
                placeholder = f"Note: {hint}" if hint else "Note: Recorded step (no action/navigation)"
                parts = [placeholder]
            lines.append(f"{step_no}. " + " | ".join(parts))
        # Default: do not truncate preview steps. Allow optional cap via env PREVIEW_MAX_STEPS.
        try:
            from os import getenv as _getenv
            limit_raw = _getenv("PREVIEW_MAX_STEPS")
            limit: Optional[int]
            if limit_raw is None or str(limit_raw).strip() == "":
                limit = None  # unlimited by default
            else:
                lowered = str(limit_raw).strip().lower()
                if lowered in {"all", "unlimited", "none"}:
                    limit = None
                else:
                    n = int(lowered)
                    limit = None if n <= 0 else n
        except Exception:
            limit = None
        return "\n".join(lines if limit is None else lines[: max(1, limit)])

    @staticmethod
    def _parse_content_snapshot(content: str) -> Optional[Dict[str, Any]]:
        if not content:
            return None
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            pass
        try:
            return ast.literal_eval(content)
        except (SyntaxError, ValueError):
            return None

    @staticmethod
    def _candidate_paths_from_metadata(metadata: Dict[str, Any], content_obj: Optional[Dict[str, Any]]) -> List[str]:
        candidates = []
        keys = [
            "file_path",
            "path",
            "filePath",
            "relative_path",
            "relativePath",
            "module_path",
            "modulePath",
        ]
        for key in keys:
            value = metadata.get(key)
            if value:
                candidates.append(str(value))
        if content_obj:
            for key in keys + ["name", "fileName", "filename"]:
                value = content_obj.get(key)
                if value:
                    candidates.append(str(value))
        return candidates

    @staticmethod
    def _normalize_relative_path(candidate: str) -> Optional[str]:
        if not candidate:
            return None
        normalized = candidate.replace("\\", "/")
        markers = ["/locators/", "/pages/", "/tests/", "/features/", "/steps/"]
        lowered = normalized.lower()
        for marker in markers:
            idx = lowered.rfind(marker)
            if idx != -1:
                rel = normalized[idx + 1 :]
                return rel
        if re.match(r"^[a-zA-Z]:", normalized):
            return None
        if normalized.startswith("/tmp"):
            return None
        return normalized

    def _locate_framework_file(
        self, framework: FrameworkProfile, metadata: Dict[str, Any], content_str: str
    ) -> Optional[Path]:
        content_obj = self._parse_content_snapshot(content_str)
        candidates = self._candidate_paths_from_metadata(metadata, content_obj)
        for candidate in candidates:
            normalized = candidate.replace("\\", "/")
            framework_root_norm = str(framework.root.resolve()).replace("\\", "/").lower()
            lowered = normalized.lower()
            if lowered.startswith(framework_root_norm):
                rel = normalized[len(framework_root_norm):].lstrip("/")
                target = (framework.root / Path(rel)).resolve()
                if target.exists():
                    return target
            rel = self._normalize_relative_path(normalized)
            if rel:
                target = (framework.root / Path(rel)).resolve()
                if target.exists():
                    return target
            name = Path(normalized).name
            if name:
                matches = list(framework.root.rglob(name))
                if matches:
                    return matches[0]
        if content_obj and "name" in content_obj:
            matches = list(framework.root.rglob(content_obj["name"]))
            if matches:
                return matches[0]
        return None

    def _filesystem_search_assets(self, framework: FrameworkProfile, scenario: str, max_results: int = 8) -> List[Dict[str, Any]]:
        """Search the framework repo for likely matching files when vector DB has no hits.
        Heuristics: match by filename and file content tokens under tests/pages/locators.
        """
        root = framework.root
        search_dirs: List[Path] = []
        for d in [framework.tests_dir, framework.pages_dir, framework.locators_dir]:
            if d and d.exists():
                search_dirs.append(d)
        search_dirs.extend(framework.additional_dirs.values())
        if not search_dirs:
            search_dirs = [root]

        tokens = self._tokenize(scenario)
        slug = _slugify(scenario)
        slug_parts = self._tokenize(slug)

        candidates: List[Tuple[int, Path]] = []
        seen: set[Path] = set()
        min_score = 6
        penalty_terms = {"supplier", "receipt", "invoice", "arinvoice", "apinvoice", "ap", "po", "procurement"}

        for base in search_dirs:
            for path in base.rglob("*.ts"):
                if path in seen:
                    continue
                seen.add(path)
                score = 0
                name = path.name.lower()
                # Filename match
                for t in slug_parts + tokens:
                    if t and t in name:
                        score += 3
                # Content match (lightweight)
                try:
                    content = path.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    content = ""
                low = content.lower()
                # Exact phrase boost
                phrase = " ".join(tokens)
                if phrase and phrase in low:
                    score += 4
                # Token overlap
                for t in tokens[:6]:  # cap tokens for perf
                    if t and t in low:
                        score += 1
                # Domain penalty if unrelated terms appear but not in scenario tokens
                for p in penalty_terms:
                    if p in low and p not in tokens:
                        score -= 2
                # Prefer tests over pages/locators in tie
                try:
                    rel = path.relative_to(root)
                    rel_low = str(rel).lower()
                    if any(seg in rel_low for seg in ["/tests/", "/specs/", "/e2e/"]):
                        score += 1
                except Exception:
                    pass
                if score > 0:
                    candidates.append((score, path))

        candidates.sort(key=lambda x: x[0], reverse=True)
        # Apply threshold to avoid unrelated matches
        filtered = [
            (s, p)
            for s, p in candidates
            if s >= min_score and (not tokens or any(t in str(p).lower() for t in tokens))
        ]
        results: List[Dict[str, Any]] = []
        for score, p in filtered[:max_results]:
            results.append({
                "path": p,
                "metadata": {"source": "filesystem", "relevance_score": score},
                "id": None,
            })
        return results

    @staticmethod
    def _tokenize(text: str) -> List[str]:
        return [tok for tok in re.split(r"[^a-zA-Z0-9]+", (text or "").lower()) if len(tok) >= 3]

    def _compute_relevance_score(self, path: Path, content: str, scenario_tokens: List[str]) -> int:
        """Compute a simple relevance score combining filename and content overlaps.
        Adds a boost for exact phrase and test locations; penalizes common unrelated domains.
        """
        name = path.name.lower()
        score = 0
        for t in scenario_tokens:
            if t in name:
                score += 3
        low = (content or "").lower()
        phrase = " ".join(scenario_tokens)
        if phrase and phrase in low:
            score += 4
        for t in scenario_tokens[:6]:
            if t in low:
                score += 1
        try:
            rel_low = str(path).lower()
            if any(seg in rel_low for seg in ["/tests/", "/specs/", "/e2e/"]):
                score += 1
        except Exception:
            pass
        penalty_terms = {"supplier", "receipt", "invoice", "arinvoice", "apinvoice", "ap", "po", "procurement"}
        for p in penalty_terms:
            if p in low and p not in scenario_tokens:
                score -= 2
        return score

    # ── assertConfig helpers ──────────────────────────────────────────────────

    @staticmethod
    def _extract_automation_id_from_html(html: str) -> Optional[str]:
        """Extract data-automation-id value from a raw HTML snippet."""
        m = re.search(r'data-automation-id=["\']([^"\']+)["\']', html or "")
        return m.group(1) if m else None

    @staticmethod
    def _selector_for_preference(step: Dict[str, Any], preference: str) -> str:
        """Return a TS-safe locator selector string for use in the locator file,
        honouring the user's choice from the Step Review UI.

        Converts Playwright method-call strings (e.g. getByRole('button',{name:'X'}))
        into selector engine strings that page.locator() accepts:
            byRole       → role=button[name='X']
            byLabel      → [aria-label='X']
            byTestId     → [data-testid='X']
            byText       → text='X'
            automationId → [data-automation-id='X']
            css          → raw CSS string
            xpath        → xpath=...
        Returns "" when the preference is not available so the caller can fall back.
        """
        import re as _re
        element = step.get("element") or {}
        html    = element.get("html") or ""
        sel     = element.get("selector") or {}
        pw      = sel.get("playwright") or {}
        css     = sel.get("css") or ""
        xpath   = sel.get("xpath") or ""

        def _first_arg(method_str: str) -> str:
            """Extract first quoted argument from a Playwright call string."""
            m = _re.search(r"['\"]([^'\"]+)['\"]", method_str or "")
            return m.group(1) if m else ""

        def _named_arg(method_str: str) -> str:
            """Extract name: '...' from a Playwright options object."""
            m = _re.search(r"name:\s*['\"]([^'\"]+)['\"]", method_str or "")
            return m.group(1) if m else ""

        if preference == "css":
            return css

        if preference == "xpath":
            return f"xpath={xpath}" if xpath else ""

        if preference == "byRole":
            raw = pw.get("byRole") or ""
            if raw:
                role = _first_arg(raw)
                name = _named_arg(raw)
                if role and name:
                    return f"role={role}[name='{name}']"
                if role:
                    return f"role={role}"
            return ""

        if preference == "byLabel":
            raw = pw.get("byLabel") or ""
            if raw:
                label = _first_arg(raw)
                if label:
                    return f"[aria-label='{label}']"
            return ""

        if preference == "byTestId":
            raw = pw.get("byTestId") or ""
            if raw:
                tid = _first_arg(raw)
                if tid:
                    return f"[data-testid='{tid}']"
            return ""

        if preference == "byText":
            raw = pw.get("byText") or ""
            if raw:
                text = _first_arg(raw)
                if text:
                    return f"text='{text}'"
            return ""

        if preference == "automationId":
            m = _re.search(r'data-automation-id=["\']([ ^"\' ]+)["\']', html)
            if m:
                return f"[data-automation-id='{m.group(1)}']"
            return ""

        if preference == "solidLocator":
            # Delegate to the deterministic Python solid-locator generator
            from app.generators.solid_locator_generator import generate_solid_locator
            return generate_solid_locator(step)

        return ""

    @staticmethod
    def _resolve_locator_from_preference(step: Dict[str, Any], preference: str) -> str:
        """Resolve the Playwright locator string from recorded selector data
        using the user's chosen preference from the review UI.

        NO generation — pure lookup from what was recorded.
        Fallback chain (per copilot-instructions priority):
            solidLocator → byRole → byLabel → byTestId → automationId → byText → css → xpath
        """
        # solidLocator: delegate to deterministic generator (html+css only, no LLM)
        if preference == "solidLocator":
            from app.generators.solid_locator_generator import generate_solid_locator
            solid = generate_solid_locator(step)
            if solid:
                # Choose quote char so the locator value doesn't break the TS string.
                # xpath=//*[@id="..."] contains double-quotes → wrap in single-quotes.
                if '"' in solid and "'" not in solid:
                    ts_lit = f"'{solid}'"
                elif "'" in solid and '"' not in solid:
                    ts_lit = f'"{solid}"'
                else:
                    ts_lit = "'" + solid.replace("'", "\\'") + "'"
                return f"locator({ts_lit})"

        element = step.get("element") or {}
        html = element.get("html") or ""
        sel = element.get("selector") or {}
        pw = sel.get("playwright") or {}
        css = sel.get("css") or ""
        xpath = sel.get("xpath") or ""
        auto_id = AgenticScriptAgent._extract_automation_id_from_html(html)

        locator_map: Dict[str, Optional[str]] = {
            "byRole":       pw.get("byRole") or None,
            "byLabel":      pw.get("byLabel") or None,
            "byTestId":     pw.get("byTestId") or None,
            "byText":       pw.get("byText") or None,
            "automationId": f'locator(\'[data-automation-id="{auto_id}"]\')'
                            if auto_id else None,
            "css":          f"locator('{css}')" if css else None,
            "xpath":        f"locator('{xpath}')" if xpath else None,
        }

        # Try the user's preferred choice first
        chosen = locator_map.get(preference)
        if chosen:
            return chosen

        # Preference was set but couldn't be resolved from recorded data.
        # Do NOT silently substitute a different locator type — honour the user's choice.
        # Only apply auto-fallback when no preference was explicitly given.
        if preference:
            return "locator('UNKNOWN')"

        # No preference given — apply fallback chain
        for key in ["byRole", "byLabel", "byTestId", "automationId", "byText", "css", "xpath"]:
            val = locator_map.get(key)
            if val:
                return val

        return "locator('UNKNOWN')"

    @staticmethod
    def _generate_step_ts_code(step: Dict[str, Any]) -> str:
        """Convert a reviewed step (with assertConfig) directly to TypeScript.

        Rules:
          skipStep=true        → commented-out line
          isAssertion=true     → expect().toContainText / toHaveText / toBeVisible
          action=input         → .fill(TEST_DATA.key)
          default              → .click()

        The locator is resolved from recorded selector data using
        locatorPreference — no generation, no guessing.
        """
        cfg = step.get("assertConfig") or {}
        is_skip = cfg.get("skipStep", False)
        is_assertion = cfg.get("isAssertion", False)
        action = step.get("action", "click")
        step_num = step.get("step", "?")
        visible = (step.get("visibleText") or step.get("navigation") or "").replace("\n", " / ")[:50]
        # Use exactly what the user selected in Step Review; empty string means no preference → auto-fallback.
        preference = cfg.get("locatorPreference") or ""

        locator = AgenticScriptAgent._resolve_locator_from_preference(step, preference)

        if is_skip:
            return f"    // [SKIPPED] Step {step_num} — {visible}"

        if is_assertion:
            test_data_key = (cfg.get("testDataKey") or "").strip()
            match_type = cfg.get("matchType") or "containsText"
            description = cfg.get("description") or f"verify '{visible}'"

            # ── Scenario 1: Static assertion — no testDataKey ──────────────
            # User wants to verify a fixed/known value is present on page.
            # Use getByText / byLabel as the locator — text IS the assertion.
            if not test_data_key:
                element = step.get("element") or {}
                sel = element.get("selector") or {}
                pw = sel.get("playwright") or {}
                # Prefer byText (text itself is visible & is the value to assert)
                if pw.get("byText"):
                    static_locator = pw["byText"]  # e.g. getByText('Logan McNeil (On Leave)')
                elif pw.get("byLabel"):
                    static_locator = pw["byLabel"]
                elif pw.get("byRole"):
                    static_locator = pw["byRole"]
                else:
                    static_locator = locator
                return (
                    f"    // [ASSERT-STATIC] Step {step_num} — {description}\n"
                    f"    await expect(page.{static_locator}).toBeVisible();"
                )

            # ── Scenario 2: Dynamic assertion — testDataKey provided ───────
            # User wants to compare runtime Excel value against what's on page.
            # Use stable structural attribute (automation-id / testid / data-qa)
            # as locator; dataRow[key] as the runtime value.
            element = step.get("element") or {}
            html = element.get("html") or ""
            sel = element.get("selector") or {}
            pw = sel.get("playwright") or {}

            # Resolve stable structural locator (priority: automation-id > testid > data-qa > role)
            stable_locator = None
            m_auto = re.search(r'data-automation-id=["\'](["\']+)["\']', html)
            if not m_auto:
                m_auto = re.search(r"data-automation-id=[\"']([^\"']+)[\"']", html)
            if m_auto:
                stable_locator = f"locator('[data-automation-id=\"{m_auto.group(1)}\"]')"
            if not stable_locator:
                m_tid = re.search(r"data-testid=[\"']([^\"']+)[\"']", html)
                if m_tid:
                    stable_locator = f"locator('[data-testid=\"{m_tid.group(1)}\"]')"
            if not stable_locator:
                m_qa = re.search(r"data-qa=[\"']([^\"']+)[\"']", html)
                if m_qa:
                    stable_locator = f"locator('[data-qa=\"{m_qa.group(1)}\"]')"
            if not stable_locator:
                stable_locator = locator  # fallback to user-selected preference

            match_map = {
                "hasText":      f"toHaveText(dataRow['{test_data_key}'])",
                "containsText": f"toContainText(dataRow['{test_data_key}'])",
                "toBeVisible":  "toBeVisible()",
                "toBeEnabled":  "toBeEnabled()",
                "toBeChecked":  "toBeChecked()",
            }
            assertion = match_map.get(match_type, f"toContainText(dataRow['{test_data_key}'])")
            return (
                f"    // [ASSERT-DYNAMIC] Step {step_num} — {description} (testDataKey: {test_data_key})\n"
                f"    await expect(page.{stable_locator}).{assertion};"
            )

        if action == "input":
            test_data_key = cfg.get("testDataKey") or "TODO_inputKey"
            return (
                f"    // [INPUT] Step {step_num} — {visible}\n"
                f"    await page.{locator}.fill(TEST_DATA.{test_data_key});"
            )

        return (
            f"    // [CLICK] Step {step_num} — {visible}\n"
            f"    await page.{locator}.click();"
        )

    def generate_script_payload(
        self,
        scenario: str,
        framework: FrameworkProfile,
        accepted_preview: str,
    ) -> Dict[str, List[Dict[str, str]]]:
        """Generate script payload using LLM with page-based generation.
        
        Always uses LLM (Copilot) to generate test scripts. The LLM is instructed to:
        - Create separate locator and page files per page when multiple pages detected
        - Use pageTitle from steps to group actions by page
        - Generate imports between files correctly
        """
        context = self.gather_context(scenario)
        vector_steps = context.get("vector_steps") or []
        if not vector_steps:
            raise ValueError(
                "No refined recorder steps available for this scenario. "
                "Please ingest the refined flow or record the scenario again."
            )
        
        # Always use LLM-enhanced generation with page-based awareness
        logger.info("[LLM Generation] Starting LLM-enhanced page-based generation")
        
        # Call LLM to generate page-based scripts
        payload = self._generate_payload_with_templates(
            scenario=scenario,
            framework=framework,
            accepted_preview=accepted_preview,
            vector_steps=vector_steps,
            use_llm_enhancement=True
        )
        
        logger.info(f"[LLM Generation] ✓ Generated {len(payload.get('locators', []))} locators, {len(payload.get('pages', []))} pages, {len(payload.get('tests', []))} tests")
        return payload
    
    @staticmethod
    def _fix_locator_quotes(content: str) -> str:
        """Post-process a TypeScript locator file to ensure string literals use a
        quote character that does not conflict with the selector value content.

        Rules
        -----
        - Value contains double-quotes  → wrap with single quotes.
          e.g.  navigatorButton: 'xpath=//*[@id="pt1:_UISmmLink"]'
        - Value contains single-quotes  → wrap with double quotes.
          e.g.  payablesButton: "[id='pt1:_UISnvr']\\:0\\:group_payables"
        - Value contains both           → double-quote outer + escape inner '"'.
        - Value contains neither        → single-quote outer (default, no change).
        """
        import re as _re

        # Matches a locator property line inside an export-default block:
        #   <indent><identifier>: <quote><value><same-or-other-quote><comma>
        # The greedy .+ between the opening quote and the closing same-type quote
        # correctly handles broken strings where inner quotes break the original
        # literal (e.g. '[id='foo']' → value captured as [id='foo']).
        _prop_re = _re.compile(
            r'^(?P<indent>[ \t]+)(?P<key>[A-Za-z_]\w*)\s*:\s*'
            r"(?P<q>['\"])(?P<value>.+)(?P=q)"
            r'(?P<trail>,?\s*)$'
        )
        # Fallback for lines whose outer quotes differ (e.g. starts ' ends "):
        _broken_re = _re.compile(
            r'^(?P<indent>[ \t]+)(?P<key>[A-Za-z_]\w*)\s*:\s*'
            r"(?P<q>['\"])(?P<value>.+)['\"]"
            r'(?P<trail>,?\s*)$'
        )

        fixed_lines = []
        for line in content.split('\n'):
            m = _prop_re.match(line) or _broken_re.match(line)
            if m:
                raw_value = m.group('value')
                has_single = "'" in raw_value
                has_double = '"' in raw_value

                if has_double and not has_single:
                    new_quoted = f"'{raw_value}'"
                elif has_single and not has_double:
                    new_quoted = f'"{raw_value}"'
                elif has_single and has_double:
                    escaped = raw_value.replace('"', '\\"')
                    new_quoted = f'"{escaped}"'
                else:
                    new_quoted = f"'{raw_value}'"  # default: single-quote

                fixed = m.group('indent') + m.group('key') + ': ' + new_quoted + m.group('trail')
                if fixed.rstrip() != line.rstrip():
                    logger.debug(f"[QuoteFix] {line.strip()!r} → {fixed.strip()!r}")
                line = fixed
            fixed_lines.append(line)

        return '\n'.join(fixed_lines)

    @staticmethod
    def _fix_pipe_selectors(content: str) -> str:
        """Post-process a TypeScript locator file to replace the Oracle JET pipe
        separator (``|``) in CSS selector values with a CSS descendant-combinator
        space.

        Oracle Fusion's recorder captures inner native-element IDs as
        ``host-element-id|input`` (e.g. ``#idcs-signin-basic-signin-form-username|input``).
        The ``|`` is not valid CSS, so Playwright throws ``Unexpected token |``.
        Replacing ``|`` with a single space produces the correct descendant selector:
            ``#idcs-signin-basic-signin-form-username|input``
            → ``#idcs-signin-basic-signin-form-username input``
        """
        import re as _re

        def _replace_pipe(m: '_re.Match') -> str:
            quote = m.group(1)
            val   = m.group(2)
            if '|' not in val:
                return m.group(0)
            # Preserve pipe in XPath selectors — e.g. xpath=//input[@id='host|input']
            if val.startswith('xpath=') or '[@' in val:
                return m.group(0)
            cleaned = ' '.join(part.strip() for part in val.split('|') if part.strip())
            if cleaned != val:
                logger.debug(f"[PipeFix] '{val}' → '{cleaned}'")
            return f"{quote}{cleaned}{quote}"

        return _re.sub(r'([\'"])([^\'"]*\|[^\'"]*?)\1', _replace_pipe, content)

    @staticmethod
    def _playwright_to_css_selector(playwright_sel: dict, element: dict) -> str:
        """Convert Playwright semantic selectors + element HTML attributes into a
        precise CSS-attribute selector string suitable for ``page.locator()``.

        The goal is to produce a **single, unambiguous** selector that will pass
        Playwright strict-mode (i.e. match exactly one element).

        Priority order (most stable → least stable):
        1. data-testid          → [data-testid='value']           (explicit test hook)
        2. byRole + name        → role=button[name='Sign In']     (semantic, unique per page)
        3. byLabel              → [aria-label='Label']            (accessible name)
        4. byPlaceholder        → [placeholder='Search']          (form inputs)
        5. data-automation-id + aria-label  → [data-automation-id='x'][aria-label='y']
           (automation-id alone is UNSTABLE in Workday — 'menuItem', 'promptLeafNode',
            'icon' etc. match dozens of elements; only use when paired with aria-label
            for uniqueness or when no Playwright selector is available)
        6. data-automation-id alone (last CSS resort before text= engine)
        7. byText + role        → role=button[name='View Profile']
        8. byText alone         → text='View Profile'
        9. raw recorder CSS     (absolute last resort)

        Returns an empty string if no reliable selector can be built.
        """
        import re as _re

        html = element.get('html', '') if isinstance(element, dict) else ''

        # ── helpers ──────────────────────────────────────────────────
        def _html_attr(attr_name: str) -> str:
            """Extract an attribute value from the HTML snippet."""
            m = _re.search(rf'{attr_name}=["\']([^"\']+)["\']', html)
            return m.group(1).strip() if m else ''

        def _pw_arg(method_key: str) -> str:
            """Extract the first string argument from a Playwright call."""
            val = playwright_sel.get(method_key, '')
            if not isinstance(val, str):
                return ''
            m = _re.search(r"['\"]([^'\"]+)['\"]", val)
            return m.group(1).strip() if m else ''

        def _quote_attr(value: str) -> str:
            """Return value safely quoted for a CSS/Playwright attribute selector.
            Uses double-quotes when the value contains a single quote (e.g. "Don't"),
            otherwise uses single-quotes. Double-quotes inside the value are escaped."""
            if "'" in value:
                escaped = value.replace('"', '\\"')
                return f'"{escaped}"'
            return f"'{value}'"

        # Pre-extract values used across multiple priority checks
        html_aria_label = _html_attr('aria-label')
        automation_id   = _html_attr('data-automation-id')
        placeholder     = _pw_arg('byPlaceholder') or _html_attr('placeholder')

        # Detect UNSTABLE automation-ids that must not be used as locators:
        #   - Contains '$'  → dynamic session IDs e.g. 'wd-CommandButton_934$20_BPF_Button_Bar'
        #   - Known generic IDs that repeat across the page (see _UNSTABLE_AUTOMATION_IDS constant)
        automation_id_is_stable = bool(
            automation_id
            and '$' not in automation_id
            and automation_id not in _UNSTABLE_AUTOMATION_IDS
        )

        role      = ''
        role_name = ''
        by_role_val = playwright_sel.get('byRole', '')
        if isinstance(by_role_val, str):
            m = _re.search(r"getByRole\(\s*['\"](\w+)['\"]", by_role_val)
            if m:
                role = m.group(1)
            # Handle both unescaped and backslash-escaped quotes inside the name value
            # e.g. name: 'Don\'t show this again'  or  name: "Don't show this again"
            m2 = (_re.search(r"name\s*:\s*'((?:[^'\\]|\\.)*)'", by_role_val) or
                  _re.search(r'name\s*:\s*"((?:[^"\\]|\\.)*)"', by_role_val))
            if m2:
                # Unescape any \" or \' escape sequences in the captured name
                role_name = m2.group(1).replace("\\'", "'").replace('\\"', '"').strip()

        by_label_val = _pw_arg('byLabel')
        by_text_val  = _pw_arg('byText')

        # ── 1. data-testid (explicit test hook, always unique) ───────
        test_id = _pw_arg('byTestId') or _html_attr('data-testid')
        if test_id:
            return f"[data-testid={_quote_attr(test_id)}]"

        # ── 2. byRole + name (semantic, unique per page context) ──────
        # Prefer this over data-automation-id because automation-ids like
        # 'menuItem', 'promptLeafNode', 'icon' are repeated across the page.
        if role and role_name:
            return f"role={role}[name={_quote_attr(role_name)}]"

        # ── 3. byLabel → aria-label HTML attribute ───────────────────
        # Only use the real HTML aria-label attribute (not derived accessible name).
        if by_label_val and html_aria_label:
            return f"[aria-label={_quote_attr(html_aria_label)}]"
        if html_aria_label and not role:
            return f"[aria-label={_quote_attr(html_aria_label)}]"
        if html_aria_label and role:
            return f"{role}[aria-label={_quote_attr(html_aria_label)}]"

        # ── 4. byPlaceholder (stable for form inputs) ────────────────
        if placeholder:
            if role:
                return f"{role}[placeholder={_quote_attr(placeholder)}]"
            return f"[placeholder={_quote_attr(placeholder)}]"

        # ── 5. data-automation-id + aria-label (unique combination) ──
        # Only use if automation-id is stable (no '$', not a known generic id).
        # e.g. 'goButton'+'Sign In' → [data-automation-id='goButton'][aria-label='Sign In']
        if automation_id_is_stable and html_aria_label:
            return f"[data-automation-id={_quote_attr(automation_id)}][aria-label={_quote_attr(html_aria_label)}]"

        # ── 6. data-automation-id alone (only if stable and no other option) ──
        # SKIP if automation-id contains '$' (dynamic session IDs like
        # 'wd-CommandButton_934$20_BPF_Button_Bar') or is a known generic id
        # that matches many elements (internalLink, menuItem, icon, etc.).
        if automation_id_is_stable:
            return f"[data-automation-id={_quote_attr(automation_id)}]"

        # ── 7. byText + role → role= engine ─────────────────────────
        if by_text_val and role:
            return f"role={role}[name={_quote_attr(by_text_val)}]"

        # ── 8. byText alone → text= engine ──────────────────────────
        if by_text_val:
            return f"text={_quote_attr(by_text_val)}"

        # ── 9. Fallback: raw CSS from recorder ───────────────────────
        selector_obj = element.get('selector', {}) if isinstance(element, dict) else {}
        if isinstance(selector_obj, dict):
            css = selector_obj.get('css', '')
            if css:
                return css

        return ''

    @staticmethod
    def _derive_locator_name(visible_text: str, action: str, element: dict, step_index: int) -> str:
        """Derive a meaningful locator name from step data.
        
        Priority:
        1. visibleText/navigation (e.g., "Feedback Received" → feedbackReceivedButton)
        2. Playwright selector label (e.g., getByLabel('Username') → usernameInput)
        3. HTML attributes (e.g., data-testid='email' → emailInput)
        4. Fallback to generic step-based name
        
        Returns:
            camelCase locator name like 'feedbackReceivedButton', 'usernameInput'
        """
        import re
        
        label = visible_text.strip() if visible_text else ""
        
        # If no visible text, try extracting from playwright selectors
        if not label:
            selector = element.get('selector', {}) if isinstance(element, dict) else {}
            pw = selector.get('playwright', {}) if isinstance(selector, dict) else {}
            if isinstance(pw, dict):
                for key, val in pw.items():
                    if isinstance(val, str):
                        # Extract label from getByRole/getByLabel/getByText/getByPlaceholder/getByTestId
                        m = re.search(r"(?:name\s*:\s*)?['\"]([^'\"]+)['\"](?:\s*\})?(?:\s*\))?$", val)
                        if m:
                            label = m.group(1)
                            break
        
        # If still no label, try HTML attributes
        if not label and isinstance(element, dict):
            html = element.get('html', '')
            if html and isinstance(html, str):
                # Only use stable semantic attributes for naming — NOT value= (too noisy/ambiguous)
                for attr in ['aria-label', 'data-testid', 'placeholder', 'name']:
                    m = re.search(rf'{attr}=["\']([^"\']+)["\']', html)
                    if m and m.group(1).strip():
                        label = m.group(1).strip()
                        break
        
        if not label:
            return f"step{step_index}Element"
        
        # Convert label to camelCase
        # Remove special chars, split into words
        words = re.sub(r'[^a-zA-Z0-9\s]', '', label).split()
        if not words:
            return f"step{step_index}Element"
        
        # Build camelCase name
        camel = words[0].lower() + ''.join(w.capitalize() for w in words[1:])
        
        # Add action-based suffix
        suffix_map = {
            'click': 'Button',
            'fill': 'Input',
            'type': 'Input',
            'input': 'Input',
            'select': 'Dropdown',
            'change': 'Dropdown',
            'check': 'Checkbox',
            'navigate': 'Link',
            'goto': 'Link',
        }
        suffix = suffix_map.get(action, 'Element')
        
        # Avoid duplicate suffix (e.g., "signInButton" when text is "Sign In" and action is "click")
        if not camel.lower().endswith(suffix.lower()):
            camel += suffix
        
        return camel

    def _scan_existing_files_for_reuse(self, framework: FrameworkProfile, page_titles: Set[str]) -> Dict[str, Dict[str, Any]]:
        """Scan existing locator and page files to find reusable matches.
        
        Returns:
            Dict mapping normalized page title to file info:
            {
                'normalized_title': {
                    'locator_file': Path,
                    'locator_content': str,
                    'existing_locators': Set[str],
                    'page_file': Path,
                    'page_content': str,
                    'existing_methods': Set[str]
                }
            }
        """
        if not framework.locators_dir or not framework.pages_dir:
            return {}
        
        existing_files = {}
        
        for page_title in page_titles:
            # Normalize page title for matching
            normalized = re.sub(r'[^a-z0-9]+', '', page_title.lower())
            
            # Scan locator files
            for loc_file in framework.locators_dir.glob("*.ts"):
                file_normalized = re.sub(r'[^a-z0-9]+', '', loc_file.stem.lower())
                if normalized in file_normalized or file_normalized in normalized:
                    try:
                        content = loc_file.read_text(encoding='utf-8')
                        # Extract locator keys: field: 'selector'
                        locator_keys = set(re.findall(r'(\w+):\s*["\']', content))
                        
                        # Extract locator name → selector value mappings
                        # Matches patterns like: rememberCheckbox: '[data-testid="chk-remember"]'
                        locator_selectors: Dict[str, str] = {}
                        for loc_match in re.finditer(r'(\w+):\s*["\']([^"\']+)["\']', content):
                            loc_name = loc_match.group(1)
                            loc_value = loc_match.group(2)
                            locator_selectors[loc_name] = loc_value
                        
                        # Find matching page file
                        page_file = None
                        page_content = ""
                        existing_methods = set()
                        
                        for pg_file in framework.pages_dir.glob("*.ts"):
                            pg_normalized = re.sub(r'[^a-z0-9]+', '', pg_file.stem.lower())
                            if normalized in pg_normalized or pg_normalized in normalized:
                                page_file = pg_file
                                page_content = pg_file.read_text(encoding='utf-8')
                                # Extract method names: async methodName(
                                existing_methods = set(re.findall(r'async\s+(\w+)\s*\(', page_content))
                                break
                        
                        existing_files[normalized] = {
                            'locator_file': loc_file,
                            'locator_content': content,
                            'existing_locators': locator_keys,
                            'locator_selectors': locator_selectors,
                            'page_file': page_file,
                            'page_content': page_content,
                            'existing_methods': existing_methods
                        }
                        break
                    except Exception as e:
                        logger.warning(f"Failed to parse {loc_file}: {e}")
        
        return existing_files
    
    def _generate_payload_with_templates(
        self,
        scenario: str,
        framework: FrameworkProfile,
        accepted_preview: str,
        vector_steps: List[Dict[str, Any]],
        use_llm_enhancement: bool = True,  # ENABLED by default for intelligent code generation
    ) -> Dict[str, List[Dict[str, str]]]:
        """Generate script payload using templates with LLM enhancement and system prompt"""
        logger.info("[LLM-Enhanced Generation] Starting code generation with system prompt integration")
        
        from .framework_templates import FrameworkTemplate, LLMEnhancedGenerator
        
        # Extract flow name from scenario
        flow_name = scenario.split("for")[-1].strip() if "for" in scenario else scenario
        flow_name = flow_name.replace("automation script", "").replace("test script", "").strip()
        
        # Get start URL from flow metadata (startUrl), NOT step pageUrl
        # pageUrl is the URL at the time of step 1 (e.g. Microsoft login redirect)
        # startUrl is the original URL the user navigated to (e.g. the app's login page)
        start_url = (
            vector_steps[0].get('startUrl', '')  # Preferred: top-level startUrl from refined JSON
            or vector_steps[0].get('pageUrl', '')  # Fallback only if startUrl missing
        ) if vector_steps else ''
        
        # Use LLM-enhanced generation with system prompt
        if use_llm_enhancement:
            logger.info("[LLM Enhancement] ENABLED - Using Copilot with system prompt")
            try:
                llm = self._ensure_llm()
                
                # Load comprehensive template from file
                template_path = Path(__file__).resolve().parent.parent.parent / "generator" / "COMPLETE_SYSTEM_PROMPT.md"
                system_prompt = ""
                if template_path.exists():
                    system_prompt = template_path.read_text(encoding='utf-8')
                    logger.info(f"[LLM Enhancement] Loaded template: {len(system_prompt)} chars")
                else:
                    logger.warning(f"[LLM Enhancement] Template not found at {template_path}")
                    # Fallback to old system prompt
                    fallback_path = Path(__file__).resolve().parent.parent.parent / "generator" / "SYSTEM_PROMPT_WITH_REFERENCES.md"
                    if fallback_path.exists():
                        system_prompt = fallback_path.read_text(encoding='utf-8')
                        logger.info(f"[LLM Enhancement] Loaded fallback prompt: {len(system_prompt)} chars")
                
                # Don't load reference files - use only our unified prompt
                # Reference files removed to ensure LLM follows our prompt exactly
                
                # Format steps with ORIGINAL Playwright selectors and suggested locator names
                steps_with_locators = []
                step_locator_names = []  # Track suggested locator names per step
                import re  # Import at method level
                for i, step in enumerate(vector_steps):
                    element = step.get('element', {})
                    if not isinstance(element, dict):
                        element = {}
                    selector_obj = element.get('selector', {})
                    if not isinstance(selector_obj, dict):
                        selector_obj = {}
                    playwright_sel = selector_obj.get('playwright', {})
                    if not isinstance(playwright_sel, dict):
                        playwright_sel = {}
                    css_sel = selector_obj.get('css', '')
                    xpath_sel = selector_obj.get('xpath', '')
                    html = element.get('html', '')
                    
                    # Derive a suggested locator name from step data
                    visible_text = str(step.get('navigation', '') or step.get('visibleText', '') or '').strip()
                    action = str(step.get('action', '')).strip().lower()
                    suggested_name = self._derive_locator_name(visible_text, action, element, i + 1)
                    step_locator_names.append(suggested_name)

                    # ── assertConfig: read user-confirmed review decisions ────
                    assert_cfg = step.get("assertConfig") or {}
                    is_skip      = assert_cfg.get("skipStep", False)
                    is_assertion = assert_cfg.get("isAssertion", False)
                    loc_pref     = assert_cfg.get("locatorPreference", "")
                    td_key       = assert_cfg.get("testDataKey", "")
                    match_type   = assert_cfg.get("matchType", "containsText")

                    # Hard-exclude skipped steps — don't even show them to the LLM
                    if is_skip:
                        logger.info(f"[assertConfig] Step {i+1} ({step.get('action')} | {step.get('navigation')}) marked skipStep=True — excluded from generation")
                        step_locator_names[i] = None  # type: ignore[assignment]
                        steps_with_locators.append(None)  # type: ignore[arg-type]
                        continue

                    actual_step_num = step.get('step') or (i + 1)
                    step_text = f"Step {actual_step_num}: [{step.get('pageTitle', 'Unknown Page')}] {step.get('action', '')} | {step.get('navigation', '')} | Data: {step.get('data', '')}"
                    step_text += f"\n  🏷️ REQUIRED LOCATOR NAME: {suggested_name}"

                    # Emit assertConfig instructions for LLM
                    if is_assertion:
                        td_key_clean = (td_key or "").strip()

                        if not td_key_clean:
                            # ── Scenario 1: Static assertion (no testDataKey) ──────────
                            # Use getByText / byLabel — the visible text IS the value.
                            _pw = (element.get("selector") or {}).get("playwright") or {}
                            _visible = str(step.get("visibleText") or step.get("navigation") or "").strip()
                            if _pw.get("byText"):
                                static_locator = f"page.{_pw['byText']}"
                            elif _pw.get("byLabel"):
                                static_locator = f"page.{_pw['byLabel']}"
                            elif _pw.get("byRole"):
                                static_locator = f"page.{_pw['byRole']}"
                            elif _visible:
                                static_locator = f"page.getByText('{_visible}')"
                            else:
                                static_locator = f"page.{self._resolve_locator_from_preference(step, loc_pref)}"
                            step_text += (
                                f"\n  ✅ ASSERTION STEP (STATIC — no testDataKey) — DO NOT emit .click() or .fill()."
                                f"\n     The user verifies a FIXED/STATIC value is present on the page."
                                f"\n     Use getByText or getByLabel — the visible text IS the assertion."
                                f"\n     Emit EXACTLY: await expect({static_locator}).toBeVisible();"
                                f"\n  📌 CONFIRMED LOCATOR   : {static_locator}"
                                f"\n  📌 CONFIRMED ASSERTION : toBeVisible()"
                                f"\n  ⚠️  DO NOT use data-automation-id or data-testid for static assertions."
                                f"\n  ⚠️  DO NOT add dataRow references — there is no testDataKey."
                            )
                        else:
                            # ── Scenario 2: Dynamic assertion (testDataKey provided) ───
                            # Use stable structural attribute as locator;
                            # compare dataRow[key] as the runtime value.
                            _html = element.get("html") or ""
                            _pw   = (element.get("selector") or {}).get("playwright") or {}
                            stable_loc = None
                            _m = re.search(r"data-automation-id=[\"']([^\"']+)[\"']", _html)
                            if _m:
                                stable_loc = f"page.locator('[data-automation-id=\"{_m.group(1)}\"]')"
                            if not stable_loc:
                                _m = re.search(r"data-testid=[\"']([^\"']+)[\"']", _html)
                                if _m:
                                    stable_loc = f"page.locator('[data-testid=\"{_m.group(1)}\"]')"
                            if not stable_loc:
                                _m = re.search(r"data-qa=[\"']([^\"']+)[\"']", _html)
                                if _m:
                                    stable_loc = f"page.locator('[data-qa=\"{_m.group(1)}\"]')"
                            if not stable_loc and loc_pref:
                                stable_loc = f"page.{self._resolve_locator_from_preference(step, loc_pref)}"
                            if not stable_loc:
                                stable_loc = f"page.{self._resolve_locator_from_preference(step, 'byRole')}"
                            _match_map = {
                                "containsText": f"toContainText(dataRow['{td_key_clean}'])",
                                "hasText":      f"toHaveText(dataRow['{td_key_clean}'])",
                                "toBeVisible":  "toBeVisible()",
                                "toBeEnabled":  "toBeEnabled()",
                                "toBeChecked":  "toBeChecked()",
                            }
                            assertion_expr = _match_map.get(match_type, f"toContainText(dataRow['{td_key_clean}'])")
                            step_text += (
                                f"\n  ✅ ASSERTION STEP (DYNAMIC — testDataKey: '{td_key_clean}') — DO NOT emit .click() or .fill()."
                                f"\n     The user verifies a DYNAMIC value from Excel column '{td_key_clean}' against the page."
                                f"\n     Emit EXACTLY: await expect({stable_loc}).{assertion_expr};"
                                f"\n  📌 CONFIRMED LOCATOR   : {stable_loc}"
                                f"\n  📌 CONFIRMED ASSERTION : {assertion_expr}"
                                f"\n  📌 testDataKey         : {td_key_clean}"
                                f"\n  📌 matchType           : {match_type}"
                                + (
                                    f"\n  ⚠️  DO NOT use getByText as locator — text may change at runtime."
                                    f"\n  ⚠️  DO NOT drop the dataRow['{td_key_clean}'] reference."
                                    f"\n  ⚠️  DO NOT switch to toBeVisible() — the value must be compared."
                                    if match_type not in ("toBeVisible", "toBeEnabled", "toBeChecked")
                                    else f"\n  ⚠️  matchType is '{match_type}' — no dataRow comparison needed. Emit {assertion_expr} only."
                                )
                            )
                    elif loc_pref:
                        # User picked a specific locator strategy — tell LLM to use it
                        resolved = self._resolve_locator_from_preference(step, loc_pref)
                        step_text += f"\n  📌 USER-SELECTED LOCATOR: page.{resolved}"

                    # Emit testDataKey for non-assertion input/fill steps
                    if td_key and not is_assertion:
                        action_str = step.get('action', '').lower()
                        if action_str in ('input', 'fill', 'type'):
                            step_text += (
                                f"\n  📌 testDataKey: '{td_key}' — test file MUST call "
                                f".fill(dataRow['{td_key}']). DO NOT use applyData(), hardcoded strings, or any other pattern."
                            )
                    # ────────────────────────────────────────────────────────

                    # Selector info for LLM — honour user's locator preference from Step Review
                    locator_info = []
                    if loc_pref:
                        # User explicitly chose a locator strategy; emit ONLY that selector.
                        user_resolved = self._resolve_locator_from_preference(step, loc_pref)
                        locator_info.append(f"  ✅ MANDATORY SELECTOR (user-selected '{loc_pref}'): page.{user_resolved}")
                        locator_info.append(f"  ⚠️ DO NOT substitute a different selector type — the user chose '{loc_pref}'.")
                    else:
                        # No preference set — show all available selectors for LLM to pick
                        if playwright_sel:
                            pw_methods = []
                            for key, value in playwright_sel.items():
                                if isinstance(value, str) and value.strip():
                                    pw_methods.append(f"page.{value}")
                            if pw_methods:
                                locator_info.append(f"  ✅ AVAILABLE SELECTORS: {', '.join(pw_methods)}")
                        if css_sel:
                            locator_info.append(f"  ⚠️ Fallback CSS (use only if no Playwright selector): {css_sel}")
                        if xpath_sel:
                            locator_info.append(f"  ⚠️ Fallback XPath (last resort): {xpath_sel}")
                    if html:
                        locator_info.append(f"  HTML: {html[:200]}...")  # Truncate long HTML
                    
                    if locator_info:
                        step_text += "\n" + "\n".join(locator_info)
                    
                    steps_with_locators.append(step_text)
                
                steps_text = "\n".join(str(s) for s in steps_with_locators)
                
                # Detect unique pages for page-based generation instruction
                page_titles = set(step.get('pageTitle', 'Unknown') for step in vector_steps)
                page_titles.discard('Unknown')
                
                # Scan existing locator and page files for reuse
                existing_files_map = self._scan_existing_files_for_reuse(framework, page_titles)
                
                # ── Reconcile derived locator names against existing page object properties ──
                # When an existing locator file has a property whose selector targets the
                # same element, remap the derived name to use the existing property name.
                # This prevents mismatches like chkrememberButton vs rememberCheckbox.
                if existing_files_map:
                    for _norm_title, file_info in existing_files_map.items():
                        loc_selectors = file_info.get('locator_selectors', {})
                        if not loc_selectors:
                            continue
                        # Build a reverse lookup: selector-fragment → existing property name
                        # e.g. 'chk-remember' → 'rememberCheckbox'
                        selector_fragments: Dict[str, str] = {}
                        for existing_name, sel_value in loc_selectors.items():
                            # Extract key identifiers from selectors
                            # data-testid="chk-remember" → chk-remember
                            for frag_match in re.finditer(r'["\']([^"\'\.\s]+)["\']', sel_value):
                                frag = frag_match.group(1).strip()
                                if frag:
                                    selector_fragments[frag.lower()] = existing_name
                            # Also store the whole selector value (normalized)
                            selector_fragments[sel_value.strip().lower()] = existing_name
                        
                        # Now check each derived name's step element for selector matches
                        for i, step in enumerate(vector_steps):
                            derived_name = step_locator_names[i]
                            if derived_name is None:  # skipped step — never remap
                                continue
                            element = step.get('element', {})
                            if not isinstance(element, dict):
                                continue
                            
                            # Gather all selector strings from this step's element
                            step_selectors: list = []
                            sel_obj = element.get('selector', {})
                            if isinstance(sel_obj, dict):
                                pw = sel_obj.get('playwright', {})
                                if isinstance(pw, dict):
                                    step_selectors.extend(str(v) for v in pw.values() if isinstance(v, str))
                                css = sel_obj.get('css', '')
                                if css:
                                    step_selectors.append(css)
                                xpath = sel_obj.get('xpath', '')
                                if xpath:
                                    step_selectors.append(xpath)
                            html_snippet = element.get('html', '')
                            if html_snippet:
                                step_selectors.append(html_snippet)
                            
                            # Check if any selector fragment matches an existing locator
                            remapped = False
                            for sel_str in step_selectors:
                                for frag_key, existing_name in selector_fragments.items():
                                    if frag_key in sel_str.lower():
                                        if derived_name != existing_name:
                                            logger.info(
                                                f"[Locator Reconciliation] Remapped '{derived_name}' → '{existing_name}' "
                                                f"(matched selector fragment '{frag_key}')"
                                            )
                                            step_locator_names[i] = existing_name
                                            remapped = True
                                            break
                                if remapped:
                                    break
                    
                    # Rebuild steps_with_locators text with reconciled names
                    reconciled_steps = []
                    for i, step_text in enumerate(steps_with_locators):
                        if step_text is None:  # skipped step — preserve sentinel for purge below
                            reconciled_steps.append(None)
                            continue
                        if i < len(step_locator_names):
                            # Replace the REQUIRED LOCATOR NAME line with the reconciled name
                            step_text = re.sub(
                                r'🏷️ REQUIRED LOCATOR NAME: \S+',
                                f'🏷️ REQUIRED LOCATOR NAME: {step_locator_names[i]}',
                                step_text
                            )
                        reconciled_steps.append(step_text)
                    steps_with_locators = reconciled_steps
                    steps_text = "\n".join(str(s) for s in steps_with_locators)
                
                # Purge skipped-step sentinels (None) inserted during assertConfig processing
                active_pairs = [
                    (txt, name)
                    for txt, name in zip(steps_with_locators, step_locator_names)
                    if txt is not None
                ]
                if active_pairs:
                    steps_with_locators, step_locator_names = zip(*active_pairs)  # type: ignore[assignment]
                    steps_with_locators = list(steps_with_locators)
                    step_locator_names = list(step_locator_names)
                else:
                    steps_with_locators = []
                    step_locator_names = []
                steps_text = "\n".join(str(s) for s in steps_with_locators)

                # Build active_vector_steps: only non-skipped steps, in flow order.
                # After the purge above, step_locator_names is compacted (None sentinels
                # removed).  We need vector_steps filtered the same way so that
                # enumerate(active_vector_steps)[i] lines up with step_locator_names[i].
                active_vector_steps = [
                    step for step in vector_steps
                    if not (step.get("assertConfig") or {}).get("skipStep", False)
                ]

                existing_files_info = ""
                if existing_files_map:
                    # Collect all suggested locator names for current flow
                    current_flow_names = set(step_locator_names)
                    
                    info_lines = []
                    for normalized, file_info in existing_files_map.items():
                        loc_file = file_info['locator_file']
                        existing_locs = file_info['existing_locators']
                        methods = file_info['existing_methods']
                        
                        # Only mention existing locators that match current flow steps
                        matching_locs = existing_locs & current_flow_names
                        new_locs = current_flow_names - existing_locs
                        unrelated_locs = existing_locs - current_flow_names
                        
                        info_lines.append(f"EXISTING FILE: {loc_file.name}")
                        if matching_locs:
                            info_lines.append(f"  ✅ Reusable (match current flow): {', '.join(sorted(matching_locs))}")
                        if unrelated_locs:
                            info_lines.append(f"  ⚠️ Unrelated to current flow (DO NOT use for new steps): {', '.join(sorted(unrelated_locs))}")
                        if new_locs:
                            info_lines.append(f"  🆕 Must ADD these new locators: {', '.join(sorted(new_locs))}")
                    
                    existing_files_info = "\n".join(info_lines) + "\n\nIMPORTANT: Each step MUST use the locator name shown in '🏷️ REQUIRED LOCATOR NAME'. Do NOT substitute with unrelated existing locators.\n"
                
                # Add explicit page separation instruction to steps
                if len(page_titles) >= 2:
                    page_list = ', '.join(f"'{title}'" for title in sorted(page_titles))
                    steps_text = f"""IMPORTANT: This flow spans {len(page_titles)} DIFFERENT PAGES: {page_list}

You MUST create SEPARATE locator and page files for EACH page:
{chr(10).join(f"- locators/{title.replace(' ', '')}Page.ts + pages/{title.replace(' ', '')}Page.pages.ts" for title in sorted(page_titles))}

STEPS BY PAGE:
{steps_text}"""
                    logger.info(f"[LLM Generation] Multiple pages detected: {sorted(page_titles)}")
                    logger.info(f"[LLM Generation] Added explicit page separation instruction to prompt")
                else:
                    logger.info(f"[LLM Generation] Single page flow - no page separation needed")
                
                # Build reference files section - REMOVED to prioritize our prompt
                reference_section = ""
                
                # Build explicit locator mapping table for the LLM
                # Convert Playwright selectors to proper CSS-attribute selectors
                # so the LLM doesn't have to do lossy conversion itself
                locator_mapping_lines = [
                    "MANDATORY LOCATOR MAPPING:",
                    "[FIXED] = Python-computed — DO NOT output in locator file (system injects automatically). Use property name in page class constructor + test steps only.",
                    "[LLM]   = Suggested selector — output in locator file export block. Property name is mandatory; selector may be refined.",
                ]
                # mandatory_locator_map: { prop_name → correct_selector } used to
                # override LLM-hallucinated values in post-processing
                mandatory_locator_map: Dict[str, str] = {}
                # solid_locator_names: set of prop names computed by Python (must not be touched by LLM)
                solid_locator_names: set = set()
                for i, step in enumerate(active_vector_steps):
                    # Index i now aligns with step_locator_names[i] because both
                    # active_vector_steps and step_locator_names have had skipped steps removed.
                    name = step_locator_names[i] if i < len(step_locator_names) else None
                    if name is None:
                        continue

                    element = step.get('element', {})
                    if not isinstance(element, dict):
                        element = {}
                    selector_obj = element.get('selector', {})
                    if not isinstance(selector_obj, dict):
                        selector_obj = {}
                    playwright_sel = selector_obj.get('playwright', {})
                    if not isinstance(playwright_sel, dict):
                        playwright_sel = {}

                    # ── Honour the user's locator preference from Step Review ──
                    assert_cfg_map = step.get("assertConfig") or {}
                    loc_pref_map   = (assert_cfg_map.get("locatorPreference") or "").strip()
                    css_selector   = ""
                    is_solid       = (loc_pref_map == "solidLocator")

                    # ── Fast path: use the pre-computed xpath stored in the JSON ──
                    # When the user confirmed solidLocator in Step Review, the API
                    # called generate_solid_locator() and stored the result in
                    # assertConfig.xpath.  Use it directly — no recomputation,
                    # no risk of the LLM corrupting it.
                    stored_xpath = (assert_cfg_map.get("xpath") or "").strip()
                    if stored_xpath:
                        css_selector = stored_xpath
                        logger.info(
                            f"[LocatorMap] Step {i+1} ({name}): using stored xpath "
                            f"from assertConfig → {css_selector}"
                        )

                    if not css_selector and loc_pref_map:
                        css_selector = self._selector_for_preference(step, loc_pref_map)
                        if css_selector:
                            logger.info(
                                f"[LocatorMap] Step {i+1} ({name}): using user preference "
                                f"'{loc_pref_map}' → {css_selector}"
                            )

                    if not css_selector:
                        # Fall back to auto-detection
                        css_selector = self._playwright_to_css_selector(playwright_sel, element)

                    if css_selector:
                        # Replace pipe separator with a space (e.g. "#id|input" → "#id input").
                        # Oracle JET records inner-element ids as "host-id|input"; the | is not
                        # valid CSS but replacing it with a space gives a correct descendant selector.
                        # Skip replacement for XPath selectors — pipe is literal in @id predicates.
                        if not css_selector.startswith('xpath=') and '[@' not in css_selector:
                            css_selector = css_selector.replace('|', ' ').strip()
                        tag = "[FIXED]" if is_solid else "[LLM]  "
                        if is_solid:
                            # ── Fix 1: Never show the xpath value to the LLM for [FIXED] entries. ──
                            # The LLM sometimes copies [FIXED] values with corruption (e.g. | → space).
                            # Hiding the value means the LLM can only see the prop name (to use in
                            # page class constructors) but can never corrupt the selector itself.
                            # Step 0b (below) injects the correct value from mandatory_locator_map.
                            locator_mapping_lines.append(
                                f"  {tag} {name}: (system-managed — use prop name in page class only, "
                                f"DO NOT output in locator file)"
                            )
                        else:
                            ts_safe = css_selector.replace('"', '\\"')
                            locator_mapping_lines.append(f"  {tag} {name}: \"{ts_safe}\"")
                        # ── Fix 2: First-wins policy — once a name is mapped, don't overwrite it. ──
                        # Multiple steps can share the same derived prop name (e.g. both step 16
                        # and step 21 are "navigatorButton").  The LAST step would overwrite the
                        # mandatory_locator_map entry, and the enforcement pass would then stamp
                        # the wrong selector into every file that references this prop.
                        # By keeping the FIRST mapping, we preserve the most-specific/earliest step.
                        if name not in mandatory_locator_map:
                            mandatory_locator_map[name] = css_selector
                        elif mandatory_locator_map[name] != css_selector:
                            logger.warning(
                                f"[LocatorMap] Name collision for '{name}' at step {i+1}: "
                                f"keeping first selector '{mandatory_locator_map[name]}', "
                                f"ignoring later '{css_selector}'"
                            )
                        if is_solid:
                            solid_locator_names.add(name)
                    else:
                        # Last resort: raw CSS from recorder
                        css = selector_obj.get('css', '')
                        if css:
                            if not css.startswith('xpath=') and '[@' not in css:
                                css = css.replace('|', ' ').strip()  # Replace pipe with space (CSS only)
                            ts_safe_css = css.replace('"', '\\"')
                            tag = "[FIXED]" if is_solid else "[LLM]  "
                            if is_solid:
                                locator_mapping_lines.append(
                                    f"  {tag} {name}: (system-managed — use prop name in page class only, "
                                    f"DO NOT output in locator file)"
                                )
                            else:
                                locator_mapping_lines.append(f"  {tag} {name}: \"{ts_safe_css}\"")
                            if name not in mandatory_locator_map:
                                mandatory_locator_map[name] = css
                            elif mandatory_locator_map[name] != css:
                                logger.warning(
                                    f"[LocatorMap] Name collision for '{name}' at step {i+1} (CSS fallback): "
                                    f"keeping first selector '{mandatory_locator_map[name]}', "
                                    f"ignoring later '{css}'"
                                )
                            if is_solid:
                                solid_locator_names.add(name)
                
                locator_mapping_table = "\n".join(locator_mapping_lines)
                
                # Use system prompt from file
                prompt = system_prompt + "\n\n" + f"""SCENARIO: {scenario}
FLOW: {flow_name}
URL: {start_url}

{existing_files_info}

{locator_mapping_table}

STEPS:
{steps_text}

CRITICAL RULES:
1. Each locator in the locator file MUST use the name from 🏷️ REQUIRED LOCATOR NAME
2. MANDATORY LOCATOR MAPPING — two types of entries:
   • [FIXED] entries: Python-computed from recorded HTML. DO NOT output these in the locator file "export default {{ }}" block — the system injects them automatically.
     Your job for [FIXED] entries is ONLY to:
       (a) declare the property in the page class     e.g.  "usernameInput: Locator;"
       (b) initialise it in the constructor           e.g.  "this.usernameInput = page.locator(locators.usernameInput).first();"
       (c) reference it correctly in the test file.
   • [LLM] entries: output ONLY these in the locator file export block. Property name is mandatory; you may keep or refine the selector value.
   NEVER convert, rephrase, strip pipes, or use :has-text() on any selector.
3. In the page class constructor, ALWAYS use page.locator(locators.name).first() — the .first() prevents strict-mode errors from duplicate DOM elements
4. In the test file, each step MUST reference the correct locator by its required name
5. Do NOT reuse existing locators for different steps - create NEW locators for NEW steps
6. For any step that shows 📌 CONFIRMED LOCATOR — use that EXACT locator expression, do NOT substitute with a different one
7. For any step that shows 📌 CONFIRMED ASSERTION — emit that EXACT expect() line, do NOT change it
8. For any step that shows 📌 testDataKey — the test file MUST use dataRow['<key>'] for that step. For input/fill steps use .fill(dataRow['<key>']). For assertion steps use it in expect(). NEVER use applyData(), hardcoded strings, or any other pattern — dataRow['<key>'] is the ONLY allowed form.
9. For ASSERTION steps with a testDataKey the locator file entry still uses the selector from MANDATORY LOCATOR MAPPING; the dataRow reference belongs ONLY in the test file expect() call
10. The test file MUST contain EXACTLY one namedStep/step block per Step number listed above — do NOT merge, collapse, skip, or reorder steps even if two steps share the same locator or selector
11. NEVER import test data as JSON — the following patterns are STRICTLY FORBIDDEN in ANY generated file:
    ❌ import testData from '../data/anything.json'
    ❌ import testData from '../data/anything.json.ts'
    ❌ const data = require('../data/anything.json')
    ALWAYS use: readExcelData(dataPath, sheetTab, excelReferenceId, idColumn) from '../util/csvFileManipulation.ts'
    If this flow has NO input steps — omit test data entirely (no readExcelData call needed)
12. NEVER generate placeholder or boilerplate test blocks — the following are STRICTLY FORBIDDEN:
    ❌ test('... - Happy Path', ...) — with generic placeholder content
    ❌ test('... - Data Driven Test', ...) — iterating over testData.testData
    ❌ test('... - Error Validation', ...) — with placeholder error scenario comments
    ❌ test('... - Error Scenarios', ...)
    Generate ONLY ONE test block using the run() pattern from the system prompt template
13. NEVER add .ts extension to import paths — the following are STRICTLY FORBIDDEN:
    ❌ import {{ X }} from '../pages/Page.pages.ts'
    ❌ import X from '../locators/Page.ts'
    ✅ CORRECT: import {{ X }} from '../pages/Page.pages'
    ✅ CORRECT: import X from '../locators/Page'
    Exception: '../util/csvFileManipulation.ts' and '../util/screenshot.ts' MAY keep .ts
14. The test file structure MUST follow EXACTLY the run() pattern shown in the system prompt:
    ✅ CORRECT structure:
       const run = (name, fn) => (shouldRun(name) ? test : test.skip)(name, fn);
       run('scenario-name', async ({{ page }}, testinfo) => {{ ... }});
    ❌ WRONG: test.describe() with separate test('Happy Path'), test('Data Driven'), test('Error') blocks

Generate complete JSON with all files. Output format:
{{
  "locators/PageName.ts": "export default {{ field: 'selector' }}",
  "pages/PageName.pages.ts": "class PageNamePage {{ ... }}",
  "tests/{flow_name}.spec.ts": "test.describe(...)"
}}
"""
                
                logger.info(f"[LLM Enhancement] Sending prompt to LLM: {len(prompt)} chars")
                logger.info(f"[LLM Enhancement] Flow name: {flow_name}, Start URL: {start_url}")
                response = llm.invoke(prompt)
                response_text = _strip_code_fences(getattr(response, "content", str(response)))
                logger.info(f"[LLM Enhancement] Received response: {len(response_text)} chars")
                logger.info(f"[LLM Enhancement] Response preview: {response_text[:200]}...")
                
                # Parse JSON response
                try:
                    # Try to extract JSON if wrapped in markdown
                    if '```json' in response_text:
                        json_start = response_text.find('```json') + 7
                        json_end = response_text.find('```', json_start)
                        response_text = response_text[json_start:json_end].strip()
                    elif '```' in response_text:
                        json_start = response_text.find('```') + 3
                        json_end = response_text.find('```', json_start)
                        response_text = response_text[json_start:json_end].strip()
                    
                    all_files = json.loads(response_text)
                    logger.info(f"[LLM Enhancement] ✓ Successfully parsed {len(all_files)} files from LLM")
                    logger.info(f"[LLM Enhancement] File keys: {list(all_files.keys())}")
                except json.JSONDecodeError as e:
                    logger.error(f"[LLM Enhancement] Failed to parse JSON: {e}")
                    logger.error(f"[LLM Enhancement] Response text: {response_text[:1000]}")
                    raise ValueError(f"LLM returned invalid JSON: {e}")
                
                # ── Post-processing: validate & repair LLM output ────────
                all_files = self._postprocess_llm_output(all_files, mandatory_locator_map, solid_locator_names)
                
            except Exception as e:
                logger.error(f"[LLM Enhancement] ✗ Failed: {type(e).__name__}: {e}")
                import traceback
                logger.error(f"[LLM Enhancement] Traceback: {traceback.format_exc()}")
                logger.error("[LLM Enhancement] Falling back to static templates")
                # Fallback to static templates — strip steps the user marked as skipped
                active_steps = [
                    s for s in vector_steps
                    if not (s.get("assertConfig") or {}).get("skipStep", False)
                ]
                all_files = FrameworkTemplate.generate_all_files(
                    flow_name=flow_name,
                    steps=active_steps,
                    start_url=start_url,
                    scenario=scenario
                )
        else:
            # Use static templates (default - no LLM needed)
            logger.info("[Static Templates] Generating code from templates (no LLM)")
            active_steps = [
                s for s in vector_steps
                if not (s.get("assertConfig") or {}).get("skipStep", False)
            ]
            all_files = FrameworkTemplate.generate_all_files(
                flow_name=flow_name,
                steps=active_steps,
                start_url=start_url,
                scenario=scenario
            )
        
        # Convert to expected payload format with smart merging
        payload = {}
        logger.info(f"[LLM Enhancement] Converting {len(all_files)} files to payload format")
        logger.info(f"[LLM Enhancement] File keys from LLM: {list(all_files.keys())}")
        
        for file_path, content in all_files.items():
            logger.info(f"[LLM Enhancement] Processing file: {file_path}")
            
            # Determine directory from file path
            if '/' in file_path:
                dir_name = file_path.split('/')[0]
                file_name = file_path.split('/', 1)[1]
            else:
                # Fallback: guess directory from file extension
                if file_path.endswith('.spec.ts'):
                    dir_name = 'tests'
                    file_name = file_path
                elif 'Page.ts' in file_path or file_path.endswith('page.ts'):
                    dir_name = 'pages'
                    file_name = file_path
                else:
                    dir_name = 'locators'
                    file_name = file_path
            
            logger.info(f"[LLM Enhancement] Mapped to: {dir_name}/{file_name}")
            
            # Smart merge: check if file exists and merge content
            if existing_files_map and dir_name in ['locators', 'pages']:
                # Find matching existing file
                file_normalized = re.sub(r'[^a-z0-9]+', '', file_name.lower())
                matching_existing = None
                for normalized, file_info in existing_files_map.items():
                    if normalized in file_normalized or file_normalized in normalized:
                        matching_existing = file_info
                        break
                
                if matching_existing:
                    if dir_name == 'locators':
                        # Merge locators
                        content = self._merge_locator_content(
                            existing_content=matching_existing['locator_content'],
                            new_content=content,
                            existing_locators=matching_existing['existing_locators']
                        )
                        logger.info(f"[Smart Merge] Merged locators into {file_name}")
                    elif dir_name == 'pages':
                        # Merge page methods
                        content = self._merge_page_content(
                            existing_content=matching_existing['page_content'],
                            new_content=content,
                            existing_methods=matching_existing['existing_methods']
                        )
                        logger.info(f"[Smart Merge] Merged page methods into {file_name}")
            
            if dir_name not in payload:
                payload[dir_name] = []
            
            # Keep the directory prefix in the path for frontend filtering
            full_path = f"{dir_name}/{file_name}" if '/' not in file_name else file_name

            # Fix quote conflicts and pipe separators in locator string literals before writing
            if dir_name == 'locators':
                content = AgenticScriptAgent._fix_locator_quotes(content)
                content = AgenticScriptAgent._fix_pipe_selectors(content)
                logger.debug(f"[LocatorFix] Applied quote-safety + pipe-fix pass to {file_name}")
            
            payload[dir_name].append({
                "path": full_path,
                "content": content
            })
            logger.info(f"[LLM Enhancement] Added to payload['{dir_name}'] with path '{full_path}' - {len(content)} chars")
        
        # Extract test data mapping from generated TEST files (applyData calls)
        test_data_mapping = []
        import re

        # ── Pre-populate from assertConfig.testDataKey on ALL steps ──────────
        # Both fill/input steps (dataRow['key']) and assertion steps (expect(...).toContainText(dataRow['key']))
        # are pre-populated here so they show correctly regardless of LLM output.
        for step in vector_steps:
            cfg = step.get("assertConfig") or {}
            td_key = (cfg.get("testDataKey") or "").strip()
            
            # ── ENHANCEMENT: Auto-populate testDataKey for input/fill steps if not set ──
            # If a step is input/fill but has NO testDataKey, derive one from the element or visible text
            if not td_key:
                action_str = step.get('action', '').lower()
                # Only auto-populate for fill/input actions, NOT for clicks or assertions
                if action_str in ('input', 'fill', 'type'):
                    # Try to derive from element attributes or visible text
                    element = step.get('element', {}) or {}
                    html = element.get('html', '').lower()
                    visible_text = step.get('visibleText', '').strip()
                    
                    # Extract a reasonable column name
                    if 'password' in html or 'password' in visible_text.lower():
                        td_key = 'Password'
                    elif 'username' in html or 'user' in html:
                        td_key = 'Username'
                    elif 'email' in html:
                        td_key = 'Email'
                    elif visible_text and visible_text not in ('', ' '):
                        # Sanitize visible text into a column name
                        td_key = visible_text.replace(' ', '').replace('?', '').strip()
                        # Capitalize first letter
                        if td_key:
                            td_key = td_key[0].upper() + td_key[1:] if len(td_key) > 1 else td_key.upper()
                    
                    if td_key:
                        logger.info(f"[Test Data Mapping] AUTO-POPULATED testDataKey for step {step.get('step', '?')}: {td_key}")
            
            if not td_key:
                continue
            if td_key in [m["columnName"] for m in test_data_mapping]:
                continue
            action_str = step.get('action', '').lower()
            if cfg.get("isAssertion"):
                action_type = "assertion"
                methods = ["expect"]
            elif action_str in ('input', 'fill', 'type'):
                action_type = "FILL"
                methods = [".fill(dataRow)"]
            else:
                action_type = "FILL"
                methods = [".fill(dataRow)"]
            test_data_mapping.append({
                "columnName": td_key,
                "occurrences": 1,
                "actionType": action_type,
                "methods": methods,
            })
            log_source = "assertConfig" if (cfg.get("testDataKey") or "").strip() else "AUTO-POPULATED"
            logger.info(f"[Test Data Mapping] Pre-populated from {log_source}: {td_key} ({action_type})")
        
        logger.info("[Test Data Mapping] Extracting data mappings from generated files")
        logger.info(f"[Test Data Mapping] Scanning {len(all_files)} files")
        
        # Extract from test files by parsing applyData() calls
        for file_path, content in all_files.items():
            logger.info(f"[Test Data Mapping] Checking file: {file_path}")
            
            if '/tests/' in file_path or file_path.startswith('tests/') or file_path.endswith('.spec.ts'):
                logger.info(f"[Test Data Mapping] Detected test file: {file_path}")
                
                # Multiple patterns to catch different applyData formats
                patterns = [
                    # Pattern 1: await page.applyData(dataRow, ["ColumnName"], 0)
                    r'await\s+\w+\.applyData\(dataRow,\s*\[([^\]]+)\](?:,\s*(\d+))?\)',
                    # Pattern 2: await pageName.applyData(dataRow, ["ColumnName"])
                    r'await\s+[a-zA-Z0-9_]+\.applyData\([^,]+,\s*\[([^\]]+)\]',
                    # Pattern 3: page.applyData(dataRow, ["ColumnName"], index)
                    r'\.applyData\(\s*dataRow\s*,\s*\[([^\]]+)\]',
                ]

                # ── NEW: scan for .fill(dataRow['key']) pattern (new-style generated code) ──
                fill_key_matches = re.findall(r'\.fill\(\s*dataRow\[[\'"]([^\'"]+)[\'"]\]\s*\)', content)
                for td_key in fill_key_matches:
                    existing = next((m for m in test_data_mapping if m['columnName'] == td_key), None)
                    if existing:
                        existing['occurrences'] += 1
                    else:
                        test_data_mapping.append({
                            'columnName': td_key,
                            'occurrences': 1,
                            'actionType': 'FILL',
                            'methods': ['.fill(dataRow)']
                        })
                    logger.info(f"[Test Data Mapping] Found .fill(dataRow['{td_key}']) in {file_path}")

                # Also capture TEST_DATA.<key> references from assertion expect() calls
                td_key_matches = re.findall(r'TEST_DATA\.([A-Za-z0-9_]+)', content)
                for td_key in td_key_matches:
                    if td_key not in [m['columnName'] for m in test_data_mapping]:
                        test_data_mapping.append({
                            'columnName': td_key,
                            'occurrences': 1,
                            'actionType': 'assertion',
                            'methods': ['expect']
                        })
                        logger.info(f"[Test Data Mapping] Found TEST_DATA ref in generated code: {td_key}")
                    else:
                        existing_td = next(m for m in test_data_mapping if m['columnName'] == td_key)
                        existing_td['occurrences'] += 1
                
                # ── ENHANCEMENT: Catch ANY method call with dataRow['key'] pattern ──
                # Matches: await pageName.stepN_fieldname(dataRow['key'] ?? '...')
                # Also matches: await pageName.setPassword(dataRow['key'])
                # This catches ALL data-driven setter methods regardless of naming convention
                method_with_datarow_pattern = r'await\s+\w+\.(\w+)\(\s*dataRow\[[\'"]([^\'"]+)[\'"]\]'
                method_matches = re.findall(method_with_datarow_pattern, content)
                for method_name, td_key in method_matches:
                    # Skip if already found via other patterns
                    if td_key in [m['columnName'] for m in test_data_mapping]:
                        existing = next((m for m in test_data_mapping if m['columnName'] == td_key), None)
                        if existing:
                            existing['occurrences'] += 1
                        continue
                    
                    test_data_mapping.append({
                        'columnName': td_key,
                        'occurrences': 1,
                        'actionType': 'FILL',
                        'methods': [f'{method_name}(dataRow)']
                    })
                    logger.info(f"[Test Data Mapping] Found {method_name}(dataRow['{td_key}']) in {file_path}")
                
                all_matches = []
                for pattern in patterns:
                    matches = re.findall(pattern, content)
                    all_matches.extend(matches)
                
                logger.info(f"[Test Data Mapping] Found {len(all_matches)} applyData calls in {file_path}")
                
                for match in all_matches:
                    # Handle both tuple (with index) and string (without index) matches
                    if isinstance(match, tuple):
                        column_list_str = match[0]
                    else:
                        column_list_str = match
                    
                    # Parse the column names array
                    column_names = re.findall(r'["\']([^"\']+)["\']', column_list_str)
                    if not column_names:
                        logger.warning(f"[Test Data Mapping] Could not parse column names from: {column_list_str}")
                        continue
                    
                    # First element is the primary Excel column name
                    primary_column = column_names[0]
                    logger.info(f"[Test Data Mapping] Found column: {primary_column}")
                    
                    # Check if this column already exists
                    existing = next((m for m in test_data_mapping if m['columnName'] == primary_column), None)
                    if existing:
                        existing['occurrences'] += 1
                        logger.info(f"[Test Data Mapping] Updated occurrences for {primary_column}: {existing['occurrences']}")
                    else:
                        test_data_mapping.append({
                            'columnName': primary_column,
                            'occurrences': 1,
                            'actionType': 'fill',  # Default to fill, can be refined later
                            'methods': ['applyData']  # Actual method used in code
                        })
                        logger.info(f"[Test Data Mapping] Added new mapping: {primary_column}")
        
        # If no mappings found from test files, extract from page files as fallback
        if not test_data_mapping:
            logger.info("[Test Data Mapping] No applyData calls found in test files, extracting from page files")
            for file_path, content in all_files.items():
                if '/pages/' in file_path or file_path.startswith('pages/'):
                    logger.info(f"[Test Data Mapping] Checking page file: {file_path}")
                    
                    # Extract from applyData method's fallbackValues
                    fallback_pattern = r'const fallbackValues: Record<string, string> = \{([^}]+)\}'
                    fallback_match = re.search(fallback_pattern, content, re.DOTALL)
                    if fallback_match:
                        fallback_content = fallback_match.group(1)
                        # Extract column names from "ColumnName": "" entries
                        column_matches = re.findall(r'["\']([^"\']+)["\']\s*:', fallback_content)
                        logger.info(f"[Test Data Mapping] Found {len(column_matches)} columns in fallbackValues")
                        
                        for column_name in column_matches:
                            if column_name not in [m['columnName'] for m in test_data_mapping]:
                                test_data_mapping.append({
                                    'columnName': column_name,
                                    'occurrences': 1,
                                    'actionType': 'fill',
                                    'methods': ['applyData']
                                })
                                logger.info(f"[Test Data Mapping] Added column from page fallback: {column_name}")
        
        payload['testDataMapping'] = test_data_mapping
        logger.info(f"[LLM Enhancement] Final payload: {list(payload.keys())}")
        logger.info(f"[LLM Enhancement] Generated {len(all_files)} files with {len(test_data_mapping)} data mappings")
        
        if test_data_mapping:
            logger.info(f"[Test Data Mapping] ✓ Successfully extracted {len(test_data_mapping)} mappings:")
            for mapping in test_data_mapping:
                logger.info(f"  - {mapping['columnName']} (occurrences: {mapping['occurrences']})")
        else:
            logger.warning("[Test Data Mapping] ⚠ No data mappings found! Checking if LLM generated applyData calls...")
            # Debug: Check if any test file has "applyData" string at all
            for file_path, content in all_files.items():
                if '/tests/' in file_path or file_path.startswith('tests/') or file_path.endswith('.spec.ts'):
                    if 'applyData' in content:
                        logger.info(f"[Test Data Mapping] DEBUG: Found 'applyData' string in {file_path}")
                        # Show a snippet
                        lines_with_apply = [line for line in content.split('\n') if 'applyData' in line]
                        for line in lines_with_apply[:3]:  # Show first 3 occurrences
                            logger.info(f"[Test Data Mapping] DEBUG:   {line.strip()}")
                    else:
                        logger.warning(f"[Test Data Mapping] DEBUG: No 'applyData' found in {file_path}")
        
        return payload
    
    def _generate_payload_with_llm(
        self,
        scenario: str,
        framework: FrameworkProfile,
        accepted_preview: str,
        context: Dict[str, Any],
    ) -> Dict[str, List[Dict[str, str]]]:
        """Generate script payload using LLM instead of deterministic templates."""
        logger.info("[LLM Payload] Generating payload using Copilot LLM")
        
        slug = _slugify(scenario)
        locators_snippet = framework.sample_snippet(framework.locators_dir, limit_files=2, max_chars=800)
        pages_snippet = framework.sample_snippet(framework.pages_dir, limit_files=2, max_chars=800)
        tests_snippet = framework.sample_snippet(framework.tests_dir, limit_files=2, max_chars=800)
        
        prompt = self.script_prompt.format(
            scenario=scenario,
            accepted_preview=accepted_preview,
            framework_summary=framework.summary(),
            locators_snippet=locators_snippet,
            pages_snippet=pages_snippet,
            tests_snippet=tests_snippet,
            slug=slug,
        )
        
        try:
            llm = self._ensure_llm()
            logger.info("[LLM Payload] Sending request to LLM")
            response = llm.invoke(prompt)
            response_text = _strip_code_fences(getattr(response, "content", str(response)))
            logger.info(f"[LLM Payload] Received response: {len(response_text)} chars")
            
            # Parse JSON response
            try:
                payload = json.loads(response_text)
                logger.info(f"[LLM Payload] Parsed payload: {list(payload.keys())}")
                return payload
            except json.JSONDecodeError as e:
                logger.error(f"[LLM Payload] Failed to parse JSON: {e}")
                logger.error(f"[LLM Payload] Response text: {response_text[:500]}")
                raise ValueError(f"LLM returned invalid JSON: {e}")
        except Exception as exc:
            logger.error(f"[LLM Payload] Failed: {exc}")
            # Fallback to deterministic generation
            logger.warning("[LLM Payload] Falling back to deterministic generation")
            vector_steps = context.get("vector_steps") or []
            return self._build_deterministic_payload(scenario, framework, vector_steps, keep_signatures=None)

    @staticmethod
    def _generate_html_css_combo(css_selector: str, element_html: str, step: Dict[str, Any]) -> str:
        """Generate CSS selector enhanced with HTML element details.
        
        Args:
            css_selector: Base CSS selector
            element_html: HTML string of the element
            step: Step dictionary with additional context
            
        Returns:
            Enhanced CSS selector with multiple element details
        """
        import re
        
        # Extract multiple attributes from HTML
        attributes = {}
        attr_patterns = {
            'name': r'name="([^"]+)"',
            'id': r'id="([^"]+)"',
            'class': r'class="([^"]+)"',
            'placeholder': r'placeholder="([^"]+)"',
            'aria-label': r'aria-label="([^"]+)"',
            'type': r'type="([^"]+)"',
            'value': r'value="([^"]+)"'
        }
        
        for attr_name, pattern in attr_patterns.items():
            match = re.search(pattern, element_html)
            if match:
                attributes[attr_name] = match.group(1)
        
        # Build enhanced selector with multiple attributes
        enhanced_parts = [css_selector]
        
        if attributes.get('id'):
            enhanced_parts.append(f"[id='{attributes['id']}']")  
        if attributes.get('name'):
            enhanced_parts.append(f"[name='{attributes['name']}']")  
        if attributes.get('aria-label'):
            enhanced_parts.append(f"[aria-label*='{attributes['aria-label'][:30]}']")  
        if attributes.get('placeholder'):
            enhanced_parts.append(f"[placeholder='{attributes['placeholder']}']")  
        if attributes.get('type'):
            enhanced_parts.append(f"[type='{attributes['type']}']")  
        
        # Always include at least 2 element details if available
        if len(enhanced_parts) >= 2:
            return ''.join(enhanced_parts[:4])  # Use up to 4 attributes for specificity
        else:
            # Fallback to original CSS
            return css_selector
    
    @staticmethod
    def _generate_enhanced_xpath(element: Dict[str, Any], step: Dict[str, Any]) -> str:
        """
        Generate enhanced XPath selectors combining multiple attributes for resilience.
        
        Args:
            element: Element dictionary containing tag, id, className, text, etc.
            step: Step dictionary containing action, navigation, and locators
            
        Returns:
            Enhanced XPath string with multiple attribute conditions
        """
        # Extract element attributes
        tag_name = element.get('tagName', '').lower() or 'input'
        elem_id = element.get('id', '').strip()
        class_name = element.get('className', '').strip()
        text_content = element.get('textContent', '').strip()
        name_attr = element.get('name', '').strip()
        placeholder = element.get('placeholder', '').strip()
        
        # Build XPath conditions
        conditions = []
        
        # Add ID condition if available (most reliable)
        if elem_id:
            conditions.append(f"@id='{elem_id}'")
        
        # Add name attribute if available
        if name_attr:
            conditions.append(f"@name='{name_attr}'")
        
        # Add placeholder for input fields
        if placeholder and tag_name in ['input', 'textarea']:
            conditions.append(f"@placeholder='{placeholder}'")
        
        # Add class if available (less reliable, so combine with others)
        if class_name:
            # Use contains for classes to handle multiple class names
            conditions.append(f"contains(@class, '{class_name.split()[0]}')")
        
        # Add text content for buttons/links
        if text_content and tag_name in ['button', 'a', 'span', 'div']:
            conditions.append(f"text()='{text_content}'")
        
        # If we have multiple conditions, combine them
        if len(conditions) >= 2:
            xpath = f"//{tag_name}[{' and '.join(conditions)}]"
        elif len(conditions) == 1:
            xpath = f"//{tag_name}[{conditions[0]}]"
        else:
            # Fallback: use tag name only (least reliable)
            xpath = f"//{tag_name}"
        
        return xpath

    def _build_page_based_payload(
        self,
        scenario: str,
        framework: FrameworkProfile,
        vector_steps: List[Dict[str, Any]],
        keep_signatures: Optional[Set[str]] = None,
    ) -> Dict[str, List[Dict[str, str]]]:
        """
        Generate payload with page-based file organization.
        Groups steps by pageTitle and generates separate files per page.
        """
        # Group steps by page title
        grouped_pages = _group_steps_by_page_title(vector_steps)
        
        # Storage for data bindings across all pages
        all_data_bindings: List[Dict[str, Any]] = []
        
        # Get existing pages and login/home URLs for smart reuse
        existing_pages = _scan_existing_pages(framework)
        existing_locators = _scan_existing_locators(framework)
        login_home_urls = _get_login_home_urls(framework)
        
        # Storage for generated files
        all_locator_files = []
        all_page_files = []
        page_imports = []  # For test file
        
        root = framework.root
        def resolve_relative(target: Path) -> str:
            return str(target.relative_to(root)).replace('\\', '/')
        
        # Process each page
        for page_title, page_steps in grouped_pages.items():
            # Use page title directly for file names (not slugified)
            # Sanitize only characters that are invalid for file names
            page_file_name = page_title.replace('/', '-').replace('\\', '-').replace(':', '-').replace('*', '-').replace('?', '-').replace('"', '').replace('<', '-').replace('>', '-').replace('|', '-')
            page_class_name = f"{_to_camel_case(_slugify(page_title)).capitalize()}Page"
            
            # Get page URL for login/home detection
            page_url = ""
            for step in page_steps:
                page_url = step.get('pageUrl') or step.get('original_url') or page_url
                if page_url:
                    break
            
            # Check if this is login or home page
            is_login = 'login' in login_home_urls and _urls_match(page_url, login_home_urls['login'])
            is_home = 'home' in login_home_urls and _urls_match(page_url, login_home_urls['home'])
            
            if is_login or is_home:
                # Skip generation, use existing page
                existing_class = "LoginPage" if is_login else "HomePage"
                existing_file = f"login.page" if is_login else "home.page"
                page_imports.append({
                    'className': existing_class,
                    'fileName': existing_file,
                    'isExisting': True,
                    'pageTitle': page_title
                })
                logger.info(f"Reusing existing {existing_class} for page: {page_title}")
                continue
            
            # Generate locators and page files for this page using page title as file name
            locators_path = (framework.locators_dir or root / 'locators') / f"{page_file_name}.locators.ts"
            page_filename = f"{page_file_name}.page.ts"
            page_path = (framework.pages_dir or root / 'pages') / page_filename
            
            # Generate locators content
            locators_content, page_data_bindings = self._generate_locators_for_page(page_steps, page_file_name)
            
            # Collect data bindings
            all_data_bindings.extend(page_data_bindings)
            
            # Generate page class content
            page_content = self._generate_page_class_for_page(
                page_steps, page_class_name, locators_path, page_path, framework
            )
            
            # Add to collections
            all_locator_files.append({'path': resolve_relative(locators_path), 'content': locators_content})
            all_page_files.append({'path': resolve_relative(page_path), 'content': page_content})
            
            page_imports.append({
                'className': page_class_name,
                'fileName': page_file_name,  # Use actual page title for imports
                'isExisting': False,
                'pageTitle': page_title,
                'varName': page_class_name[0].lower() + page_class_name[1:] if page_class_name else 'page'
            })
        
        # Generate single test file that orchestrates all pages
        # Use flow_name from steps if available, otherwise slugify scenario
        flow_name = vector_steps[0].get('flow_name') if vector_steps else None
        test_slug = flow_name if flow_name else _slugify(scenario)
        test_path = (framework.tests_dir or root / 'tests') / f"{test_slug}.spec.ts"
        test_content = self._generate_multi_page_test(scenario, page_imports, grouped_pages, test_path, framework)
        
        # Build test data mapping from collected bindings
        test_data_mapping = []
        data_key_map = {}
        for binding in all_data_bindings:
            data_key = binding['data_key']
            if data_key not in data_key_map:
                data_key_map[data_key] = {
                    'columnName': data_key,
                    'occurrences': 0,
                    'actionType': binding['action_category'],
                    'methods': []
                }
            data_key_map[data_key]['occurrences'] += 1
            data_key_map[data_key]['methods'].append(binding['method_name'])
        
        test_data_mapping = list(data_key_map.values())
        
        # Debug: Log the paths being returned
        logger.info(f"Page-based payload: {len(all_locator_files)} locators, {len(all_page_files)} pages, 1 test")
        for loc_file in all_locator_files:
            logger.info(f"  Locator path: {loc_file['path']}")
        for page_file in all_page_files:
            logger.info(f"  Page path: {page_file['path']}")
        logger.info(f"  Test path: {resolve_relative(test_path)}")
        
        return {
            'locators': all_locator_files,
            'pages': all_page_files,
            'tests': [{'path': resolve_relative(test_path), 'content': test_content}],
            'testDataMapping': test_data_mapping
        }

    def _generate_locators_for_page(
        self, page_steps: List[Dict[str, Any]], page_slug: str
    ) -> Tuple[str, List[Dict[str, Any]]]:
        """Generate locators file content for a single page and extract data bindings."""
        selector_to_key: Dict[str, str] = {}
        used_keys: set[str] = set()
        entries: List[Tuple[str, str]] = []
        data_bindings: List[Dict[str, Any]] = []
        method_names: set[str] = set()
        
        for index, step in enumerate(page_steps):
            element = step.get('element') or {}
            selector_obj = element.get('selector', {})
            visible_text = step.get('visibleText', '').strip()
            playwright_sel = selector_obj.get('playwright', {})
            cfg = step.get('assertConfig') or {}
            locator_preference = cfg.get('locatorPreference') or ''

            # Initialize selector variable
            selector = None
            selector_source = None

            # USER PREFERENCE: If the user selected a locator strategy in Step Review,
            # honour it exclusively — do NOT fall through to any auto-priority chain.
            if locator_preference:
                user_sel = AgenticScriptAgent._selector_for_preference(step, locator_preference)
                if user_sel:
                    selector = user_sel
                    selector_source = f'user-preference:{locator_preference}'
                    logger.info(f"Step {index + 1}: Using user-selected '{locator_preference}': {selector}")
                else:
                    logger.warning(f"Step {index + 1}: User preference '{locator_preference}' resolved empty; falling back to auto-detection")

            # AUTO-DETECTION (only when user has NOT selected a preference)
            if not selector:
                # 1: Playwright locators — byTestId > byRole > byLabel > byText
                if playwright_sel and isinstance(playwright_sel, dict):
                    for pw_key in ['byTestId', 'byRole', 'byLabel', 'byText']:
                        pw_value = playwright_sel.get(pw_key)
                        if pw_value:
                            selector = pw_value
                            selector_source = f"playwright.{pw_key}"
                            logger.info(f"Step {index + 1}: Auto-detected Playwright {pw_key}: {selector}")
                            break

            if not selector:
                # 2: CSS with data attributes
                css_selector = selector_obj.get('css', '')
                if css_selector and ('data-testid' in css_selector or 'data-automation-id' in css_selector):
                    selector = css_selector
                    selector_source = "css (data-attribute)"
                    logger.info(f"Step {index + 1}: Auto-detected CSS with data attribute: {selector}")

            if not selector:
                # 3: CSS selector
                css_selector = selector_obj.get('css', '')
                if css_selector:
                    selector = css_selector
                    selector_source = "css"
                    logger.info(f"Step {index + 1}: Auto-detected CSS: {selector}")

            if not selector:
                # 4: XPath (last resort)
                xpath_selector = selector_obj.get('xpath', '')
                if xpath_selector:
                    selector = f"xpath={xpath_selector}" if not xpath_selector.startswith('xpath=') else xpath_selector
                    selector_source = "xpath"
                    logger.info(f"Step {index + 1}: Auto-detected XPath: {selector}")
            
            if not selector:
                logger.warning(f"No selector found for step {index + 1}, skipping")
                continue
            
            # Skip duplicates
            if selector in selector_to_key:
                continue
            
            # Generate key name from navigation or action
            navigation = step.get('navigation', '')
            action = step.get('action', '')
            base_name = navigation or action or f'step{index + 1}'
            base_key = _to_camel_case(base_name) or f'step{index + 1}'
            key = base_key
            suffix = 2
            while key in used_keys:
                key = f"{base_key}{suffix}"
                suffix += 1
            
            selector_to_key[selector] = key
            used_keys.add(key)
            entries.append((key, selector))
            
            # Extract data bindings for input/select fields
            action_lower = action.lower()
            if action_lower in ['input', 'fill', 'type', 'select']:
                data_key = _extract_data_key(step)
                if not data_key:
                    # Extract from navigation
                    data_key = navigation.replace('Enter', '').replace('Select', '').replace('Choose', '').strip()
                
                if data_key:
                    action_category = 'select' if action_lower == 'select' else 'fill'
                    
                    method_suffix = _to_camel_case(data_key)
                    if method_suffix:
                        method_suffix = method_suffix[:1].upper() + method_suffix[1:]
                    else:
                        method_suffix = key.title()
                    
                    # Use method_suffix as the actual column name (what code expects)
                    actual_column_name = method_suffix
                    
                    prefix = 'set' if action_category != 'select' else 'select'
                    candidate_name = prefix + method_suffix
                    if candidate_name in method_names:
                        counter = 2
                        base_candidate = candidate_name
                        while candidate_name in method_names:
                            candidate_name = f"{base_candidate}{counter}"
                            counter += 1
                    method_names.add(candidate_name)
                    
                    normalised_key = re.sub(r'[^a-z0-9]+', '', actual_column_name.lower())
                    data_bindings.append({
                        'locator_key': key,
                        'data_key': actual_column_name,
                        'normalised': normalised_key,
                        'method_name': candidate_name,
                        'fallback': _extract_data_value(step),
                        'action_category': action_category,
                    })
        
        # Generate locators file
        locators_lines = ['const locators = {'] + [
            f"  {key}: {json.dumps(selector)}," for key, selector in entries
        ] + ['};', '', 'export default locators;']
        
        return "\n".join(locators_lines) + os.linesep, data_bindings
    
    def _generate_page_class_for_page(
        self,
        page_steps: List[Dict[str, Any]],
        page_class_name: str,
        locators_path: Path,
        page_path: Path,
        framework: FrameworkProfile
    ) -> str:
        """Generate page class file content for a single page with full structure."""
        
        # Extract locator keys and data bindings
        locator_keys = []
        data_bindings = []
        used_keys = set()
        method_names = set()
        
        for index, step in enumerate(page_steps):
            # Generate locator key name
            navigation = step.get('navigation', '')
            action = step.get('action', '')
            base_name = navigation or action or f'step{index + 1}'
            base_key = _to_camel_case(base_name) or f'step{index + 1}'
            key = base_key
            suffix = 2
            while key in used_keys:
                key = f"{base_key}{suffix}"
                suffix += 1
            used_keys.add(key)
            locator_keys.append(key)
            
            # Extract data bindings
            action_lower = action.lower()
            if action_lower in ['input', 'fill', 'type', 'select']:
                data_key = _extract_data_key(step)
                if not data_key:
                    data_key = navigation.replace('Enter', '').replace('Select', '').replace('Choose', '').strip()
                
                if data_key:
                    action_category = 'select' if action_lower == 'select' else 'fill'
                    method_suffix = _to_camel_case(data_key)
                    if method_suffix:
                        method_suffix = method_suffix[:1].upper() + method_suffix[1:]
                    else:
                        method_suffix = key.title()
                    
                    # Use method_suffix as the actual column name (what code expects)
                    actual_column_name = method_suffix
                    
                    prefix = 'set' if action_category != 'select' else 'select'
                    candidate_name = prefix + method_suffix
                    if candidate_name in method_names:
                        counter = 2
                        base_candidate = candidate_name
                        while candidate_name in method_names:
                            candidate_name = f"{base_candidate}{counter}"
                            counter += 1
                    method_names.add(candidate_name)
                    
                    data_bindings.append({
                        'locator_key': key,
                        'data_key': actual_column_name,
                        'method_name': candidate_name,
                        'action_category': action_category,
                    })
        
        # Start building page class
        page_lines = [
            "import { Page, Locator } from '@playwright/test';",
            'import HelperClass from "../util/methods.utility.ts";',
            f'import locators from "{_relative_import(page_path, locators_path)}";',
            '',
            f'class {page_class_name} {{',
            '  page: Page;',
            '  helper: HelperClass;',
        ]
        
        # Add locator properties
        for key in locator_keys:
            page_lines.append(f'  {key}: Locator;')
        
        page_lines.extend([
            '',
            '  constructor(page: Page) {',
            '    this.page = page;',
            '    this.helper = new HelperClass(page);',
        ])
        
        # Initialize locators in constructor
        for key in locator_keys:
            page_lines.append(f'    this.{key} = page.locator(locators.{key});')
        
        page_lines.extend([
            '  }',
            '',
            '  private coerceValue(value: unknown): string {',
            '    if (value === undefined || value === null) {',
            "      return '';",
            '    }',
            '    if (typeof value === \'number\') {',
            '      return `${value}`;',
            '    }',
            '    if (typeof value === \'string\') {',
            '      return value;',
            '    }',
            "    return `${value ?? ''}`;",
            '  }',
            '',
            '  private normaliseDataKey(value: string): string {',
            "    return (value || '').replace(/[^a-z0-9]+/gi, '').toLowerCase();",
            '  }',
            '',
            "  private resolveDataValue(formData: Record<string, any> | null | undefined, key: string, fallback: string = ''): string {",
            '    const target = this.normaliseDataKey(key);',
            '    if (formData) {',
            '      for (const entryKey of Object.keys(formData)) {',
            '        if (this.normaliseDataKey(entryKey) === target) {',
            '          const candidate = this.coerceValue(formData[entryKey]);',
            "          if (candidate.trim() !== '') {",
            '            return candidate;',
            '          }',
            '        }',
            '      }',
            '    }',
            '    return this.coerceValue(fallback);',
            '  }',
        ])
        
        # Add setter methods for data bindings
        for binding in data_bindings:
            method_name = binding['method_name']
            locator_key = binding['locator_key']
            action_category = binding['action_category']
            
            page_lines.extend([
                '',
                '  async ' + method_name + '(value: unknown): Promise<void> {',
                '    const finalValue = this.coerceValue(value);',
                f'    await this.{locator_key}.fill(finalValue);',
                '  }',
            ])
        
        # Add applyData method if there are data bindings
        if data_bindings:
            page_lines.extend([
                '',
                '  async applyData(formData: Record<string, any> | null | undefined, keys?: string[], index: number = 0): Promise<void> {',
                '    // Data values come from Excel files in ../data/ folder via formData parameter',
                '    const fallbackValues: Record<string, string> = {',
            ])
            
            for binding in data_bindings:
                data_key = binding['data_key']
                page_lines.append(f'      "{data_key}": "",  // Provide via Excel data file')
            
            page_lines.extend([
                '    };',
                '    const targetKeys = Array.isArray(keys) && keys.length ? keys.map((key) => this.normaliseDataKey(key)) : null;',
                '    const shouldHandle = (key: string) => {',
                '      if (!targetKeys) {',
                '        return true;',
                '      }',
                '      return targetKeys.includes(this.normaliseDataKey(key));',
                '    };',
            ])
            
            for binding in data_bindings:
                data_key = binding['data_key']
                method_name = binding['method_name']
                page_lines.extend([
                    f'    if (shouldHandle("{data_key}")) {{',
                    f'      await this.{method_name}(this.resolveDataValue(formData, "{data_key}", fallbackValues["{data_key}"] ?? \'\'));',
                    '    }',
                ])
            
            page_lines.append('  }')
        
        page_lines.extend([
            '}',
            '',
            f'export default {page_class_name};'
        ])
        
        return "\n".join(page_lines) + os.linesep
    
    def _generate_multi_page_test(
        self,
        scenario: str,
        page_imports: List[Dict[str, Any]],
        grouped_pages: Dict[str, List[Dict[str, Any]]],
        test_path: Path,
        framework: FrameworkProfile
    ) -> str:
        """Generate test file that orchestrates multiple pages."""
        scenario_literal = json.dumps(scenario)
        
        spec_lines = [
            'import { test } from "./testSetup";',
        ]
        
        # Add imports for all pages
        for page_info in page_imports:
            class_name = page_info['className']
            file_name = page_info['fileName']
            if page_info['isExisting']:
                # Import from pages directory
                spec_lines.append(f'import {class_name} from "../pages/{file_name}";')
            else:
                # Import generated page
                page_path = framework.pages_dir / f"{class_name}.ts"
                rel_import = _relative_import(test_path, page_path)
                spec_lines.append(f'import {class_name} from "{rel_import}";')
        
        spec_lines.extend([
            '',
            f'test.describe({scenario_literal}, () => {{',
        ])
        
        # Declare page object variables
        for page_info in page_imports:
            class_name = page_info['className']
            var_name = page_info.get('varName', class_name[:1].lower() + class_name[1:])
            spec_lines.append(f'  let {var_name}: {class_name};')
        
        spec_lines.extend([
            '',
            f'  test({scenario_literal}, async ({{ page }}) => {{',
        ])
        
        # Extract start URL from metadata (prefer startUrl from refined JSON)
        start_url = ''
        if grouped_pages:
            first_page_steps = next(iter(grouped_pages.values()))
            if first_page_steps:
                # Use startUrl from metadata first, fallback to pageUrl
                start_url = first_page_steps[0].get('startUrl') or first_page_steps[0].get('pageUrl') or first_page_steps[0].get('original_url') or ''
        
        # Add navigation to start URL
        if start_url:
            spec_lines.append(f'    await page.goto({json.dumps(start_url)});')
            spec_lines.append('')
        
        # Initialize page objects
        for page_info in page_imports:
            class_name = page_info['className']
            var_name = page_info.get('varName', class_name[:1].lower() + class_name[1:])
            spec_lines.append(f'    {var_name} = new {class_name}(page);')
        
        spec_lines.append('')
        
        # Generate test steps for each page
        for page_info in page_imports:
            page_title = page_info['pageTitle']
            var_name = page_info.get('varName')
            page_steps = grouped_pages.get(page_title, [])
            
            if not page_steps:
                continue
            
            spec_lines.append(f'    // {page_title} steps')
            
            for step in page_steps:
                action = step.get('action', '').lower()
                element_name = step.get('element_name') or step.get('element_type') or 'element'
                
                # Generate method call based on action
                if action in ['click', 'click button', 'button_click']:
                    spec_lines.append(f'    await {var_name}.click{_to_camel_case(element_name).capitalize()}();')
                elif action in ['fill', 'fill text', 'input', 'type']:
                    spec_lines.append(f'    await {var_name}.fill{_to_camel_case(element_name).capitalize()}("value");  // TODO: Replace with actual value')
                elif action in ['select', 'dropdown']:
                    spec_lines.append(f'    await {var_name}.select{_to_camel_case(element_name).capitalize()}("option");  // TODO: Replace with actual option')
                elif action in ['check', 'checkbox']:
                    spec_lines.append(f'    await {var_name}.check{_to_camel_case(element_name).capitalize()}();')
                elif action in ['navigate', 'goto']:
                    page_url = step.get('pageUrl') or step.get('original_url') or ''
                    if page_url and page_url != start_url:
                        spec_lines.append(f'    await page.goto({json.dumps(page_url)});')
                else:
                    # Generic action comment
                    spec_lines.append(f'    // TODO: {action} on {element_name}')
            
            spec_lines.append('')
        
        spec_lines.extend([
            '  });',
            '});'
        ])
        
        return "\n".join(spec_lines) + os.linesep

    def _build_deterministic_payload(
        self,
        scenario: str,
        framework: FrameworkProfile,
        vector_steps: List[Dict[str, Any]],
        keep_signatures: Optional[Set[str]] = None,
    ) -> Dict[str, List[Dict[str, str]]]:
        # Check if steps have pageTitle enrichment for page-based generation
        page_titles = set()
        for step in vector_steps:
            page_title = step.get('pageTitle') or step.get('page_title')
            if page_title and page_title != 'Unknown':
                page_titles.add(page_title)
        
        logger.info(f"[Page Detection] Found {len(page_titles)} unique pages: {sorted(page_titles)}")
        logger.info(f"[Page Detection] First step data: {vector_steps[0] if vector_steps else 'No steps'}")
        
        if len(page_titles) >= 2:  # Use page-based generation only if we have 2+ distinct pages
            logger.info(f"Page-based generation: {len(page_titles)} unique pages detected")
            logger.info(f"Pages: {sorted(page_titles)}")
            return self._build_page_based_payload(scenario, framework, vector_steps, keep_signatures)
        else:
            logger.info(f"Single-file generation: Only {len(page_titles)} unique page(s) detected, using single-file approach")
        
        # Single page or no page info - use original single-file generation
        slug = _slugify(scenario)
        root = framework.root

        def resolve_relative(target: Path) -> str:
            return str(target.relative_to(root)).replace('\\', '/')

        if framework.locators_dir:
            locators_path = framework.locators_dir / f"{slug}.ts"
        else:
            locators_path = root / 'locators' / f"{slug}.ts"
        if framework.pages_dir:
            page_filename = f"{_to_camel_case(slug).capitalize() or 'Generated'}Page.ts"
            page_path = framework.pages_dir / page_filename
        else:
            page_path = root / 'pages' / f"{_to_camel_case(slug).capitalize() or 'Generated'}Page.ts"
        if framework.tests_dir:
            test_path = framework.tests_dir / f"{slug}.spec.ts"
        else:
            test_path = root / 'tests' / f"{slug}.spec.ts"

        search_dirs: List[Path] = []
        if framework.pages_dir and framework.pages_dir.exists():
            search_dirs.append(framework.pages_dir)
        else:
            fallback_pages_dir = root / 'pages'
            if fallback_pages_dir.exists():
                search_dirs.append(fallback_pages_dir)

        login_page_file: Optional[Path] = None
        home_page_file: Optional[Path] = None

        for directory in search_dirs:
            matches = list(directory.glob('**/login.page.ts'))
            if matches:
                login_page_file = matches[0]
                break

        for directory in search_dirs:
            matches = list(directory.glob('**/home.page.ts'))
            if matches:
                home_page_file = matches[0]
                break

        login_key_candidates = {
            "username",
            "userid",
            "user",
            "signin",
            "sign_in",
            "password",
            "enterpasscode",
            "passcode",
            "verify",
        }

        selector_to_key: Dict[str, str] = {}
        used_keys: set[str] = set()
        entries: List[Tuple[str, str]] = []
        entry_keys: set[str] = set()
        step_refs: List[Dict[str, Any]] = []
        data_bindings: List[Dict[str, Any]] = []
        method_names: set[str] = set()

        if keep_signatures is not None and len(keep_signatures) < 2:
            keep_signatures = None

        effective_steps: List[Dict[str, Any]]
        if keep_signatures:
            filtered_steps = [
                step for step in vector_steps if _step_signature(step) in keep_signatures
            ]
            effective_steps = filtered_steps or vector_steps
            # Debug: show what was filtered
            print(f"[DEBUG] Filtered {len(vector_steps)} -> {len(effective_steps)} steps based on preview signatures")
        else:
            effective_steps = vector_steps

        for index, step in enumerate(effective_steps):
            locators = step.get('locators') or {}
            signature = _step_signature(step)
            if keep_signatures is not None and signature not in keep_signatures:
                continue
            # Priority: 1) playwright 2) css 3) xpath
            selector = _normalize_selector(
                locators.get('playwright')
                or locators.get('css')
                or locators.get('stable')
                or locators.get('xpath')
                or locators.get('raw_xpath')
                or locators.get('selector')
                or ''
            )
            if not selector:
                element = step.get('element') or {}
                selector = _normalize_selector(
                    element.get('playwright')
                    or element.get('css')
                    or element.get('stable')
                    or element.get('xpath')
                    or element.get('raw_xpath')
                )
            if not selector:
                raise ValueError(
                    f"No selector resolved for step {index + 1} "
                    f"(action={step.get('action')!r}, navigation={step.get('navigation')!r}). "
                    'Ensure the refined recorder flow includes CSS or stable selectors.'
                )

            if selector in selector_to_key:
                key = selector_to_key[selector]
            else:
                base_name = (
                    locators.get('name')
                    or locators.get('title')
                    or locators.get('labels')
                    or step.get('navigation')
                    or step.get('action')
                    or f'step{index + 1}'
                )
                base_key = _to_camel_case(base_name) or f'step{index + 1}'
                key = base_key
                suffix = 2
                while key in used_keys:
                    key = f"{base_key}{suffix}"
                    suffix += 1
                selector_to_key[selector] = key
                used_keys.add(key)

            navigation = step.get('navigation') or ''
            nav_lower = navigation.lower()
            handled_by: Optional[str] = None
            key_lower = key.lower()

            if login_page_file:
                login_keywords = [
                    'user name',
                    'username',
                    'password',
                    'sign in',
                    'signin',
                    'passcode',
                    'verify',
                    'login page',
                ]
                if any(term in nav_lower for term in login_keywords) or any(candidate in key_lower for candidate in login_key_candidates):
                    handled_by = 'login'

            if not handled_by and key not in entry_keys:
                entries.append((key, selector))
                entry_keys.add(key)

            step_ref: Dict[str, Any] = {
                'key': key,
                'action': (step.get('action') or '').lower(),
                'data': _extract_data_value(step),
                'raw': step,
            }
            if handled_by:
                step_ref['handled_by'] = handled_by
            step_refs.append(step_ref)

            data_key = _extract_data_key(step)
            if data_key and not handled_by:
                action_lower = (step.get('action') or '').lower()
                action_category = 'fill'
                if 'select' in action_lower or 'dropdown' in nav_lower or 'choose' in nav_lower:
                    action_category = 'select'
                method_suffix = _to_camel_case(data_key) or _to_camel_case(navigation) or key
                if method_suffix:
                    method_suffix = method_suffix[:1].upper() + method_suffix[1:]
                else:
                    method_suffix = key.title()
                
                # Use method_suffix as the actual column name (what code expects)
                actual_column_name = method_suffix
                
                prefix = 'set' if action_category != 'select' else 'select'
                candidate_name = prefix + (method_suffix[:1].upper() + method_suffix[1:])
                if candidate_name in method_names:
                    counter = 2
                    base_candidate = candidate_name
                    while candidate_name in method_names:
                        candidate_name = f"{base_candidate}{counter}"
                        counter += 1
                method_names.add(candidate_name)
                normalised_key = re.sub(r'[^a-z0-9]+', '', actual_column_name.lower())
                data_bindings.append(
                    {
                        'locator_key': key,
                        'data_key': actual_column_name,
                        'normalised': normalised_key,
                        'method_name': candidate_name,
                        'fallback': _extract_data_value(step),
                        'action_category': action_category,
                    }
                )
                step_ref['data_key'] = data_key
                step_ref['method_name'] = candidate_name
                step_ref['action_category'] = action_category

        locators_lines = ['const locators = {'] + [
            f"  {key}: {json.dumps(selector)}," for key, selector in entries
        ] + ['};', '', 'export default locators;']
        locators_content = "\n".join(locators_lines) + os.linesep

        page_class = _to_camel_case(Path(page_path).stem).capitalize() or 'GeneratedPage'
        page_var = page_class[:1].lower() + page_class[1:] if page_class else 'pageObject'
        page_lines: List[str] = [
            "import { Page, Locator } from '@playwright/test';",
            f'import locators from "{_relative_import(page_path, locators_path)}";',
        ]

        helper_candidates = [
            root / 'util' / 'methods.utility.ts',
            root / 'util' / 'methods.utility',
            root / 'utils' / 'methods.utility.ts',
            root / 'utils' / 'methods.utility',
        ]
        helper_path = next((candidate for candidate in helper_candidates if candidate.exists()), None)
        helper_available = helper_path is not None
        if helper_available:
            page_lines.insert(
                1,
                f'import HelperClass from "{_relative_import(page_path, helper_path)}";',
            )
        for binding in data_bindings:
            binding['use_helper'] = helper_available and binding['action_category'] == 'select'

        page_lines.append('')
        page_lines.append(f'class {page_class} {{')
        page_lines.append('  page: Page;')
        if helper_available:
            page_lines.append('  helper: HelperClass;')
        for key, _ in entries:
            page_lines.append(f'  {key}: Locator;')
        page_lines.append('')
        page_lines.append('  constructor(page: Page) {')
        page_lines.append('    this.page = page;')
        if helper_available:
            page_lines.append('    this.helper = new HelperClass(page);')
        for key, _ in entries:
            page_lines.append(f'    this.{key} = page.locator(locators.{key});')
        page_lines.append('  }')

        if data_bindings:
            page_lines.append('')
            page_lines.append("  private coerceValue(value: unknown): string {")
            page_lines.append("    if (value === undefined || value === null) {")
            page_lines.append("      return '';")
            page_lines.append('    }')
            page_lines.append("    if (typeof value === 'number') {")
            page_lines.append("      return `${value}`;")
            page_lines.append('    }')
            page_lines.append("    if (typeof value === 'string') {")
            page_lines.append('      return value;')
            page_lines.append('    }')
            page_lines.append("    return `${value ?? ''}`;")
            page_lines.append('  }')
            page_lines.append('')
            page_lines.append("  private normaliseDataKey(value: string): string {")
            page_lines.append("    return (value || '').replace(/[^a-z0-9]+/gi, '').toLowerCase();")
            page_lines.append('  }')
            page_lines.append('')
            page_lines.append("  private resolveDataValue(formData: Record<string, any> | null | undefined, key: string, fallback: string = ''): string {")
            page_lines.append('    const target = this.normaliseDataKey(key);')
            page_lines.append('    if (formData) {')
            page_lines.append('      for (const entryKey of Object.keys(formData)) {')
            page_lines.append('        if (this.normaliseDataKey(entryKey) === target) {')
            page_lines.append('          const candidate = this.coerceValue(formData[entryKey]);')
            page_lines.append("          if (candidate.trim() !== '') {")
            page_lines.append('            return candidate;')
            page_lines.append('          }')
            page_lines.append('        }')
            page_lines.append('      }')
            page_lines.append('    }')
            page_lines.append('    return this.coerceValue(fallback);')
            page_lines.append('  }')

        fallback_map: Dict[str, str] = {}
        for binding in data_bindings:
            fallback_map[binding['data_key']] = ""

        for binding in data_bindings:
            method_name = binding['method_name']
            locator_key = binding['locator_key']
            action_category = binding['action_category']
            use_helper = binding['use_helper']
            page_lines.append('')
            page_lines.append(f'  async {method_name}(value: unknown): Promise<void> {{')
            page_lines.append('    const finalValue = this.coerceValue(value);')
            if action_category == 'select' and use_helper:
                page_lines.append(f'    await this.helper.compoundElementSelection(this.{locator_key}, finalValue);')
            elif action_category == 'select':
                page_lines.append(f'    await this.{locator_key}.selectOption(finalValue);')
            else:
                page_lines.append(f'    await this.{locator_key}.fill(finalValue);')
            page_lines.append('  }')

        if data_bindings:
            # Track occurrences of each data key
            from collections import defaultdict
            key_occurrences: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for binding in data_bindings:
                key_occurrences[binding['data_key']].append(binding)
            
            page_lines.append('')
            page_lines.append('  async applyData(formData: Record<string, any> | null | undefined, keys?: string[], index: number = 0): Promise<void> {')
            page_lines.append('    const fallbackValues: Record<string, string> = {')
            for data_key, fallback in fallback_map.items():
                page_lines.append(f"      {json.dumps(data_key)}: {json.dumps(fallback or '')},")
            page_lines.append('    };')
            page_lines.append('    const targetKeys = Array.isArray(keys) && keys.length ? keys.map((key) => this.normaliseDataKey(key)) : null;')
            page_lines.append('    const shouldHandle = (key: string) => {')
            page_lines.append('      if (!targetKeys) {')
            page_lines.append('        return true;')
            page_lines.append('      }')
            page_lines.append('      return targetKeys.includes(this.normaliseDataKey(key));')
            page_lines.append('    };')
            
            # Generate if blocks with index tracking for duplicate keys
            for data_key, bindings_list in key_occurrences.items():
                if len(bindings_list) == 1:
                    # Single occurrence - no index needed
                    binding = bindings_list[0]
                    method_name = binding['method_name']
                    page_lines.append(f"    if (shouldHandle({json.dumps(data_key)})) {{")
                    page_lines.append(f"      await this.{method_name}(this.resolveDataValue(formData, {json.dumps(data_key)}, fallbackValues[{json.dumps(data_key)}] ?? ''));")
                    page_lines.append('    }')
                else:
                    # Multiple occurrences - use index to select which one
                    page_lines.append(f"    if (shouldHandle({json.dumps(data_key)})) {{")
                    page_lines.append(f"      const value = this.resolveDataValue(formData, {json.dumps(data_key)}, fallbackValues[{json.dumps(data_key)}] ?? '');")
                    for idx, binding in enumerate(bindings_list):
                        method_name = binding['method_name']
                        if idx == 0:
                            page_lines.append(f"      if (index === {idx}) {{")
                        else:
                            page_lines.append(f"      }} else if (index === {idx}) {{")
                        page_lines.append(f"        await this.{method_name}(value);")
                    page_lines.append('      }')  # Close the if-else chain
                    page_lines.append('    }')  # Close the shouldHandle if
            page_lines.append('  }')

        page_lines.append('}')
        page_lines.append('')
        page_lines.append(f'export default {page_class};')
        page_content = "\n".join(page_lines) + os.linesep

        scenario_literal = json.dumps(scenario)
        spec_lines = [
            'import { test } from "./testSetup";',
            f'import PageObject from "{_relative_import(test_path, page_path)}";',
        ]
        # Only import LoginPage/HomePage if they actually exist in framework
        if login_page_file and login_page_file.exists():
            spec_lines.append(f'import LoginPage from "{_relative_import(test_path, login_page_file)}";')
        if home_page_file and home_page_file.exists():
            spec_lines.append(f'import HomePage from "{_relative_import(test_path, home_page_file)}";')

        spec_lines.extend([
            'import { getTestToRun, shouldRun, readExcelData } from "../util/csvFileManipulation.ts";',
            'import { attachScreenshot, namedStep } from "../util/screenshot.ts";',
            "import * as dotenv from 'dotenv';",
            '',
            "const path = require('path');",
            "const fs = require('fs');",
            '',
            'dotenv.config();',
            'let executionList: any[];',
            '',
            f'test.describe({scenario_literal}, () => {{',
            '  test.beforeAll(() => {',
            '    try {',
            "      const testManagerPath = path.join(__dirname, '../testmanager.xlsx');",
            '      if (fs.existsSync(testManagerPath)) {',
            "        executionList = getTestToRun(testManagerPath);",
            '      } else {',
            "        console.log('[TEST MANAGER] testmanager.xlsx not found - all tests will run');",
            '        executionList = [];',
            '      }',
            '    } catch (error) {',
            "      console.warn('[TEST MANAGER] Failed to load testmanager.xlsx - all tests will run. Error:', error.message);",
            '      executionList = [];',
            '    }',
            '  });',
            f'  let {page_var}: PageObject;',
        ])

        # Only declare page variables if files actually exist
        if login_page_file and login_page_file.exists():
            spec_lines.append('  let loginPage: LoginPage;')
        if home_page_file and home_page_file.exists():
            spec_lines.append('  let homePage: HomePage;')
        spec_lines.append('')
        spec_lines.append('  const run = (name: string, fn: ({ page }, testinfo: any) => Promise<void>) =>')
        spec_lines.append('    (shouldRun(name) ? test : test.skip)(name, fn);')
        spec_lines.append('')
        spec_lines.append(f'  run({scenario_literal}, async ({{ page }}, testinfo) => {{')
        spec_lines.append(f'    {page_var} = new PageObject(page);')
        # Only initialize page objects if files actually exist
        if login_page_file and login_page_file.exists():
            spec_lines.append('    loginPage = new LoginPage(page);')
        if home_page_file and home_page_file.exists():
            spec_lines.append('    homePage = new HomePage(page);')
        spec_lines.extend([
            '    const testCaseId = testinfo.title;',
            "    const testRow: Record<string, any> = executionList?.find((row: any) => row['TestCaseID'] === testCaseId) ?? {};",
            "    // Only use defaults if DatasheetName is explicitly provided (not empty)",
            "    const datasheetFromExcel = String(testRow?.['DatasheetName'] ?? '').trim();",
            "    const dataSheetName = datasheetFromExcel || '';",
            "    const envReferenceId = (process.env.REFERENCE_ID || process.env.DATA_REFERENCE_ID || '').trim();",
            "    const excelReferenceId = String(testRow?.['ReferenceID'] ?? '').trim();",
            "    const dataReferenceId = envReferenceId || excelReferenceId;",
            "    if (dataReferenceId) {",
            "      console.log(`[ReferenceID] Using: ${dataReferenceId} (source: ${envReferenceId ? 'env' : 'excel'})`);",
            "    }",
            "    const dataIdColumn = String(testRow?.['IDName'] ?? '').trim();",
            "    const dataSheetTab = String(testRow?.['SheetName'] ?? testRow?.['Sheet'] ?? '').trim();",
            "    const dataDir = path.join(__dirname, '../data');",
            '    fs.mkdirSync(dataDir, { recursive: true });',
            '    let dataRow: Record<string, any> = {};',
            '    const ensureDataFile = (): string | null => {',
            '      if (!dataSheetName) {',
            "        // No datasheet configured - skip data loading (optional datasheet)",
            '        return null;',
            '      }',
            '      const expectedPath = path.join(dataDir, dataSheetName);',
            '      if (!fs.existsSync(expectedPath)) {',
            '        const caseInsensitiveMatch = (() => {',
            '          try {',
            '            const entries = fs.readdirSync(dataDir, { withFileTypes: false });',
            '            const target = dataSheetName.toLowerCase();',
            '            const found = entries.find((entry) => entry.toLowerCase() === target);',
            '            return found ? path.join(dataDir, found) : null;',
            '          } catch (err) {',
            "            console.warn(`[DATA] Unable to scan data directory for ${dataSheetName}:`, err);",
            '            return null;',
            '          }',
            '        })();',
            '        if (caseInsensitiveMatch) {',
            '          return caseInsensitiveMatch;',
            '        }',
            "        const message = `Test data file '${dataSheetName}' not found in data/. Upload the file before running '${testCaseId}'.`;",
            "        console.warn(`[DATA] ${message}`);",
            '        throw new Error(message);',
            '      }',
            '      return expectedPath;',
            '    };',
            "    const normaliseKey = (value: string) => value.replace(/[^a-z0-9]/gi, '').toLowerCase();",
            '    const findMatchingDataKey = (sourceKey: string) => {',
            '      if (!sourceKey || !dataRow) {',
            '        return undefined;',
            '      }',
            '      const normalisedSource = normaliseKey(sourceKey);',
            '      return Object.keys(dataRow || {}).find((candidate) => normaliseKey(String(candidate)) === normalisedSource);',
            '    };',
            '    const getDataValue = (sourceKey: string, fallback: string) => {',
            '      if (!sourceKey) {',
            '        return fallback;',
            '      }',
            "      const directKey = findMatchingDataKey(sourceKey) || findMatchingDataKey(sourceKey.replace(/([A-Z])/g, '_$1'));",
            '      if (directKey) {',
            '        const candidate = dataRow?.[directKey];',
            "        if (candidate !== undefined && candidate !== null && `${candidate}`.trim() !== '') {",
            '          return `${candidate}`;',
            '        }',
            '      }',
            '      return fallback;',
            '    };',
            '    const dataPath = ensureDataFile();',
            '    if (dataPath && dataReferenceId && dataIdColumn) {',
            "      dataRow = readExcelData(dataPath, dataSheetTab || '', dataReferenceId, dataIdColumn) ?? {};",
            '      if (!dataRow || Object.keys(dataRow).length === 0) {',
            "        console.warn(`[DATA] Row not found in ${dataSheetName} for ${dataIdColumn}='${dataReferenceId}'.`);",
            '      }',
            '    } else if (!dataSheetName) {',
            "      console.log(`[DATA] No DatasheetName configured for ${testCaseId}. Test will run with hardcoded/default values.`);",
            '    } else if (dataSheetName && (!dataReferenceId || !dataIdColumn)) {',
            "      const missingFields = [];",
            "      if (!dataReferenceId) missingFields.push('ReferenceID');",
            "      if (!dataIdColumn) missingFields.push('IDName');",
            "      const message = `DatasheetName='${dataSheetName}' is provided but ${missingFields.join(' and ')} ${missingFields.length > 1 ? 'are' : 'is'} missing. Please provide ${missingFields.join(' and ')} in testmanager.xlsx for '${testCaseId}'.`;",
            "      console.error(`[DATA] ${message}`);",
            '      throw new Error(message);',
            '    }',
            '',
        ])

        login_step_emitted = False
        has_data_bindings = bool(data_bindings)
        test_step_counter = 0  # Separate counter for actual test steps (excludes login)
        
        # Extract original_url from first step (all steps should have the same original_url)
        original_url = ""
        first_non_login_selector = ""
        for ref in step_refs:
            raw = ref.get('raw') or {}
            original_url = raw.get('original_url') or original_url
            # Find first non-login step selector for waitForSelector
            if ref.get('handled_by') != 'login' and not first_non_login_selector:
                # Get selector from step_refs entry
                key = ref.get('key')
                if key:
                    # We'll use this key to generate the wait statement later
                    first_non_login_selector = key
        
        # Always emit navigation step as Step 0 if original_url is present
        if original_url:
            note = 'Navigate to application'
            step_title = json.dumps(f'Step {test_step_counter} - {note}')
            spec_lines.append(f'    await namedStep({step_title}, page, testinfo, async () => {{')
            spec_lines.append('      // Navigate to the application URL')
            spec_lines.append(f'      await page.goto({json.dumps(original_url)});')
            spec_lines.append('      const screenshot = await page.screenshot();')
            spec_lines.append(f'      attachScreenshot({step_title}, testinfo, screenshot);')
            spec_lines.append('    });')
            spec_lines.append('')
            test_step_counter += 1

        for idx, ref in enumerate(step_refs):
            raw = ref.get('raw') or {}
            handled_by = ref.get('handled_by')
            home_method = ref.get('home_method')

            # Skip any login steps (should already be filtered, but just in case)
            if handled_by == 'login':
                continue

            # Generate actual test step with correct sequential numbering
            note = raw.get('navigation') or raw.get('action') or raw.get('expected') or f'Step {test_step_counter}'
            step_title = json.dumps(f'Step {test_step_counter} - {note}')
            comment = raw.get('navigation') or raw.get('action') or ''
            key = ref.get('key')
            action = ref.get('action') or ''
            data_value = ref.get('data') or ''
            locator_expr = f"{page_var}.{key}" if key else ''

            spec_lines.append(f'    await namedStep({step_title}, page, testinfo, async () => {{')
            if comment:
                spec_lines.append(f'      // {comment}')
            fallback_literal = json.dumps(data_value or '')
            data_expr = fallback_literal
            if key:
                data_expr = f"getDataValue({json.dumps(key)}, {fallback_literal})"

            if has_data_bindings and ref.get('data_key'):
                keys_literal = json.dumps([ref['data_key']])
                # Track which occurrence of this data key we're at
                data_key = ref['data_key']
                occurrence_index = sum(1 for prev_ref in step_refs[:idx] if prev_ref.get('data_key') == data_key)
                spec_lines.append(f'      await {page_var}.applyData(dataRow, {keys_literal}, {occurrence_index});')
            elif key and any(token in action for token in ['fill', 'type', 'enter']):
                spec_lines.append(f'      await {locator_expr}.fill({data_expr});')
            elif key and 'select' in action:
                spec_lines.append(f'      await {locator_expr}.selectOption({data_expr});')
            elif key and 'press' in action:
                press_value = json.dumps(data_value or 'Enter')
                spec_lines.append(f'      await {locator_expr}.press({press_value});')
            elif 'goto' in action or 'navigate' in action:
                spec_lines.append(f'      await page.goto({data_expr});')
            elif key:
                spec_lines.append(f'      await {locator_expr}.click();')
            else:
                spec_lines.append('      // TODO: No selector provided by refined flow.')
            if raw.get('expected'):
                spec_lines.append(f"      // Expected: {raw['expected']}")
            spec_lines.append('      const screenshot = await page.screenshot();')
            spec_lines.append(f'      attachScreenshot({step_title}, testinfo, screenshot);')
            spec_lines.append('    });')
            spec_lines.append('')
            test_step_counter += 1  # Increment counter for each actual test step
        spec_lines.append('  });')
        spec_lines.append('});')
        spec_content = "\n".join(spec_lines).rstrip() + os.linesep

        # Build test data mapping for UI display
        test_data_mapping = []
        for data_key in sorted(fallback_map.keys()):
            bindings_for_key = [b for b in data_bindings if b['data_key'] == data_key]
            occurrences = len(bindings_for_key)
            action_types = list({b['action_category'] for b in bindings_for_key})
            test_data_mapping.append({
                'columnName': data_key,
                'occurrences': occurrences,
                'actionType': action_types[0] if len(action_types) == 1 else 'mixed',
                'methods': [b['method_name'] for b in bindings_for_key]
            })

        return {
            'locators': [
                {'path': resolve_relative(locators_path), 'content': locators_content}
            ],
            'pages': [
                {'path': resolve_relative(page_path), 'content': page_content}
            ],
            'tests': [
                {'path': resolve_relative(test_path), 'content': spec_content}
            ],
            'testDataMapping': test_data_mapping,
        }

    @staticmethod
    def _validate_ts_export_block(content: str, filename: str) -> list:
        """Structural validator for a TypeScript 'export default { }' locator file.
        Returns a list of error strings (empty list = valid)."""
        import re as _re2
        errors: list = []
        if not _re2.search(r'export\s+default\s*\{', content):
            errors.append(f"{filename}: missing 'export default {{' block")
            return errors
        m = _re2.search(r'export\s+default\s*\{(.+?)\}\s*;?\s*$', content, _re2.DOTALL)
        if not m:
            errors.append(filename + ": export default block not properly closed with '}'")
            return errors
        body = m.group(1)
        prop_line = _re2.compile(
            r'''^\s{0,6}(\w+)\s*:\s*(?:"[^"]*"|'[^']*')\s*,?\s*$'''
        )
        real_entries = []
        for i, line in enumerate(body.splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith('//'):
                continue
            real_entries.append((i, line, stripped))
            if not prop_line.match(line):
                errors.append(f"{filename}: line {i} invalid syntax: {stripped!r}")
        # check missing commas on all but the last entry
        for pos, (i, line, stripped) in enumerate(real_entries[:-1]):
            if not line.rstrip().endswith(','):
                errors.append(
                    f"{filename}: missing trailing comma after line {i}: {stripped!r}"
                )
        return errors

    @staticmethod
    def _fix_ts_export_block(content: str) -> str:
        """Auto-fix common TS locator file issues: missing commas, malformed lines."""
        import re as _re2
        m = _re2.search(r'(export\s+default\s*\{)(.+?)(\}\s*;?\s*)$', content, _re2.DOTALL)
        if not m:
            return content
        prefix, body = m.group(1), m.group(2)
        prop_re = _re2.compile(
            r'''^(\s{0,6}\w+\s*:\s*(?:"[^"]*"|'[^']*'))\s*,?\s*$'''
        )
        body_lines = body.splitlines()
        real_lines = [
            (i, line) for i, line in enumerate(body_lines)
            if line.strip() and not line.strip().startswith('//')
        ]
        fixed: list = []
        for pos, (i, line) in enumerate(real_lines):
            pm = prop_re.match(line)
            if pm:
                is_last = (pos == len(real_lines) - 1)
                fixed.append(pm.group(1) + ('' if is_last else ','))
            else:
                logger.warning(f"[TSFix] Dropping malformed locator line: {line.strip()!r}")
        return prefix + '\n' + '\n'.join(fixed) + '\n};\n'

    def _postprocess_llm_output(
        self,
        all_files: Dict[str, str],
        mandatory_locator_map: Optional[Dict[str, str]] = None,
        solid_locator_names: Optional[set] = None,
    ) -> Dict[str, str]:
        """Validate and repair LLM-generated code before writing to disk.

        Checks:
        1. Every locator key in a locator file has a matching property + constructor
           init in the paired page class.  If missing, the property and init line
           are auto-injected.
        2. Removes any ``:has-text()`` selectors the LLM may have slipped in,
           replacing them with ``text='...'`` equivalents.
        3. Ensures page class constructors use ``.first()`` on every locator.
        4. Enforces mandatory_locator_map — Python-computed selectors always win
           over LLM-generated values.  solidLocator entries are replaced verbatim;
           other preferences are a safety net.
        """
        import re as _re

        # ── 0. Enforce mandatory locator values (Python always wins over LLM) ──
        # Root cause of previous bug: the old pattern [^"\'"]* stopped at the first
        # quote of the OPPOSITE kind, so XPath strings like
        #   "xpath=//input[@id='host|input']"  (double-quoted TS, inner single)
        # were never matched and the LLM-corrupted value survived.
        # Fix: try each quote style separately so inner quotes are allowed freely.
        if mandatory_locator_map:
            for fpath, content in list(all_files.items()):
                norm = fpath.replace('\\', '/')
                if not ('/locators/' in norm or norm.startswith('locators/')):
                    continue
                changed = False
                for prop_name, correct_sel in mandatory_locator_map.items():
                    # Decide the TS quote wrapper for the correct selector.
                    # Use single-quote wrapper when selector contains double-quotes
                    # (e.g. xpath=//*[@id="adf:colon"]) — otherwise double-quote.
                    if '"' in correct_sel and "'" not in correct_sel:
                        correct_ts = f"'{correct_sel}'"
                    else:
                        escaped = correct_sel.replace('"', '\\"')
                        correct_ts = f'"{escaped}"'

                    replaced = False
                    # ── Try double-quoted wrapper first (allows inner single quotes)
                    pat_dq = _re.compile(
                        rf'(\b{_re.escape(prop_name)}\s*:\s*)"([^"]*)"'
                    )
                    def _rep_dq(m, sel=correct_sel, cts=correct_ts):
                        existing_raw = m.group(2).replace('\\"', '"')
                        if existing_raw == sel:
                            return m.group(0)
                        logger.info(f'[PostProcess/Enforce] {prop_name}: "{existing_raw}" → "{sel}"')
                        return f'{m.group(1)}{cts}'
                    new_content = pat_dq.sub(_rep_dq, content)
                    if new_content != content:
                        content = new_content
                        changed = True
                        replaced = True

                    if not replaced:
                        # ── Try single-quoted wrapper (allows inner double quotes)
                        pat_sq = _re.compile(
                            rf"(\b{_re.escape(prop_name)}\s*:\s*)'([^']*)'"
                        )
                        def _rep_sq(m, sel=correct_sel, cts=correct_ts):
                            if m.group(2) == sel:
                                return m.group(0)
                            logger.info(f"[PostProcess/Enforce] {prop_name}: '{m.group(2)}' → '{sel}'")
                            return f'{m.group(1)}{cts}'
                        new_content = pat_sq.sub(_rep_sq, content)
                        if new_content != content:
                            content = new_content
                            changed = True

                if changed:
                    all_files[fpath] = content

        # ── 0b. Inject [FIXED] entries that LLM was told to omit from locator file ─
        # The prompt instructs LLM NOT to output [FIXED] entries in the locator file
        # export block (to prevent XPath corruption).  We inject them here so the
        # locator file is complete before the page-class pairing check in step 2b.
        #
        # SCOPING RULE: a [FIXED] prop is injected into a locator file ONLY IF the
        # page class file paired to that locator file actually references the prop name.
        # This prevents props belonging to CloudSignInPage leaking into MonitorProcessesPage.
        if solid_locator_names and mandatory_locator_map:
            # Build a quick lookup: norm(page_file_path) → page_file_content
            _page_map: Dict[str, str] = {}
            for _fp, _fc in all_files.items():
                _n = _fp.replace('\\', '/')
                if '/pages/' in _n or _n.startswith('pages/'):
                    _page_map[_n] = _fc

            def _find_paired_page(loc_fpath: str) -> Optional[str]:
                """Return the content of the page file that imports this locator file."""
                # Derive the base name from the locator path, e.g.
                #   locators/CloudSignInPage.ts  →  cloudsigninpage
                loc_base = _re.sub(r'^.*locators/', '', loc_fpath.replace('\\', '/'))
                loc_base = _re.sub(r'\.ts$', '', loc_base).lower()
                loc_base_norm = _re.sub(r'[^a-z0-9]', '', loc_base)
                best: Optional[str] = None
                best_score = 0
                for pg_path, pg_content in _page_map.items():
                    pg_base = _re.sub(r'^.*pages/', '', pg_path)
                    pg_base = _re.sub(r'\.pages\.ts$|\.ts$', '', pg_base).lower()
                    pg_base_norm = _re.sub(r'[^a-z0-9]', '', pg_base)
                    # Score by longest common prefix of normalised names
                    common = len(_re.match(
                        r'^(' + _re.escape(pg_base_norm) + r')', loc_base_norm
                    ).group(0) if _re.match(r'^' + _re.escape(pg_base_norm[:4]), loc_base_norm) else '')
                    score = common + (100 if pg_base_norm in loc_base_norm or loc_base_norm in pg_base_norm else 0)
                    if score > best_score:
                        best_score = score
                        best = pg_content
                return best

            for fpath, content in list(all_files.items()):
                norm = fpath.replace('\\', '/')
                if not ('/locators/' in norm or norm.startswith('locators/')):
                    continue

                paired_page = _find_paired_page(fpath)

                entries_to_inject: list = []
                for prop_name in sorted(solid_locator_names):  # deterministic order
                    correct_sel = mandatory_locator_map.get(prop_name)
                    if not correct_sel:
                        continue

                    # ── Scope guard ──────────────────────────────────────────────
                    # If we found a paired page class, only inject this prop when
                    # the page class actually references it.  If no page was paired
                    # (unusual), fall through and inject anyway as a safety net.
                    if paired_page is not None:
                        # Accept both   this.propName   and   locators.propName
                        if not _re.search(
                            rf'\b{_re.escape(prop_name)}\b', paired_page
                        ):
                            logger.debug(
                                f"[PostProcess/FIXED-inject] Skipping '{prop_name}' "
                                f"for {fpath} — not referenced in paired page class"
                            )
                            continue

                    # Skip if already present — step 0 already enforced the value.
                    if _re.search(rf'\b{_re.escape(prop_name)}\s*:', content):
                        continue

                    # Build TS literal
                    if '"' in correct_sel and "'" not in correct_sel:
                        correct_ts = f"'{correct_sel}'"
                    else:
                        escaped = correct_sel.replace('"', '\\"')
                        correct_ts = f'"{escaped}"'
                    entries_to_inject.append((prop_name, correct_ts))
                    logger.info(
                        f"[PostProcess/FIXED-inject] Queued for {fpath}: "
                        f"{prop_name}: {correct_ts}"
                    )

                if entries_to_inject:
                    export_m = _re.search(r'export\s+default\s*\{', content)
                    if export_m:
                        # Brace-depth walk to find the matching closing }
                        brace_depth = 0
                        close_pos = -1
                        for idx in range(export_m.end() - 1, len(content)):
                            if content[idx] == '{':
                                brace_depth += 1
                            elif content[idx] == '}':
                                brace_depth -= 1
                                if brace_depth == 0:
                                    close_pos = idx
                                    break
                        if close_pos != -1:
                            # Ensure the last existing entry has a trailing comma
                            body_before = content[:close_pos]
                            body_before = _re.sub(
                                r'''((?:"[^"]*"|'[^']*'))(?=\s*\n\s*\})''',
                                r'\1,',
                                body_before,
                            )
                            inject_lines = "\n".join(
                                f"  {p}: {ts}," for p, ts in entries_to_inject
                            )
                            content = (
                                body_before
                                + "\n"
                                + inject_lines
                                + "\n"
                                + content[close_pos:]
                            )
                            all_files[fpath] = content
                            logger.info(
                                f"[PostProcess/FIXED-inject] Injected "
                                f"{len(entries_to_inject)} FIXED entr(y/ies) into {fpath}: "
                                f"{[p for p, _ in entries_to_inject]}"
                            )
                        else:
                            logger.warning(
                                f"[PostProcess/FIXED-inject] Could not find closing '}}' "
                                f"in export default block of {fpath}"
                            )
                    else:
                        logger.warning(
                            f"[PostProcess/FIXED-inject] No 'export default {{' found "
                            f"in {fpath} — skipping FIXED injection"
                        )

        # ── 0c. Validate + auto-fix every locator file ───────────────────────────
        # Catches: missing commas between entries, malformed lines from LLM or
        # injection edge-cases, unclosed export blocks.
        for fpath, content in list(all_files.items()):
            norm = fpath.replace('\\', '/')
            if not ('/locators/' in norm or norm.startswith('locators/')):
                continue
            errors = self._validate_ts_export_block(content, fpath)
            if errors:
                logger.warning(
                    f"[PostProcess/Validate] Syntax issues detected in {fpath}:"
                )
                for err in errors:
                    logger.warning(f"  ⚠ {err}")
                fixed_content = self._fix_ts_export_block(content)
                remaining = self._validate_ts_export_block(fixed_content, fpath)
                if not remaining:
                    logger.info(
                        f"[PostProcess/Validate] ✅ Auto-fixed {fpath}"
                    )
                    all_files[fpath] = fixed_content
                else:
                    logger.error(
                        f"[PostProcess/Validate] ❌ Could not auto-fix {fpath}:"
                    )
                    for err in remaining:
                        logger.error(f"    {err}")

        # ── 1. Build map: locator file → locator keys + selectors ───
        locator_files: Dict[str, Dict[str, str]] = {}  # filepath → { key: selector }
        page_files: Dict[str, str] = {}                 # filepath → content

        for fpath, content in all_files.items():
            norm = fpath.replace('\\', '/')
            if '/locators/' in norm or norm.startswith('locators/'):
                keys: Dict[str, str] = {}
                for m in _re.finditer(r'(\w+)\s*:\s*["\']([^"\']+)["\']', content):
                    keys[m.group(1)] = m.group(2)
                locator_files[fpath] = keys
            elif '/pages/' in norm or norm.startswith('pages/'):
                page_files[fpath] = content

        # ── 2. Pair locator file → page file by name similarity ─────
        def _normalise(s: str) -> str:
            return _re.sub(r'[^a-z0-9]', '', s.lower())

        for loc_path, loc_keys in locator_files.items():
            loc_norm = _normalise(loc_path)
            # Find the matching page file
            best_page_path = None
            best_score = 0
            for pg_path in page_files:
                pg_norm = _normalise(pg_path)
                # Simple overlap score
                overlap = len(set(loc_norm) & set(pg_norm))
                if pg_norm in loc_norm or loc_norm in pg_norm:
                    overlap += 100
                if overlap > best_score:
                    best_score = overlap
                    best_page_path = pg_path
            if not best_page_path:
                continue

            page_content = all_files[best_page_path]

            # ── 2a. Fix :has-text() in the locator file ─────────────
            loc_content = all_files[loc_path]

            # ── 2a-i. Strip pipe suffix from selectors (e.g. "#id|input" → "#id") ─
            # Playwright throws "Unexpected token |" if pipe is left in CSS selectors
            pipe_matches = _re.findall(
                r'(\w+)\s*:\s*(["\'])([^"\']*)\|[^"\']*\2',
                loc_content
            )
            for loc_name, quote, before_pipe in pipe_matches:
                # Skip XPath selectors — pipe is literal in @id predicates like xpath=//input[@id='host|input']
                if before_pipe.lstrip().startswith('xpath=') or '[@' in before_pipe:
                    continue
                old_val = f"{before_pipe}|{loc_content.split(before_pipe + '|')[1].split(quote)[0]}"
                new_val = before_pipe.rstrip()
                old_str = f"{quote}{old_val}{quote}"
                new_str = f"{quote}{new_val}{quote}"
                loc_content = loc_content.replace(old_str, new_str, 1)
                loc_keys[loc_name] = new_val
                logger.info(f"[PostProcess] Stripped pipe suffix in {loc_path}: {loc_name}: {old_val} → {new_val}")

            # Simpler regex fallback — catches any quoted value containing |
            def _strip_pipe(m: '_re.Match') -> str:
                quote   = m.group(1)
                val     = m.group(2)
                # Preserve pipe in XPath selectors — e.g. xpath=//input[@id='host|input']
                if val.startswith('xpath=') or '[@' in val:
                    return m.group(0)
                # Replace | with space: "#id|input" → "#id input" (CSS descendant selector).
                # Do NOT strip — losing the element after | breaks the selector target.
                cleaned = ' '.join(part.strip() for part in val.split('|') if part.strip())
                if cleaned != val:
                    logger.info(f"[PostProcess] Replaced pipe in selector: '{val}' → '{cleaned}'")
                return f"{quote}{cleaned}{quote}"

            loc_content = _re.sub(
                r'(["\'])([^"\']*\|[^"\']*?)\1',
                _strip_pipe,
                loc_content
            )
            all_files[loc_path] = loc_content

            # ── 2a-ii. Fix apostrophes inside single-quoted CSS attribute values ──
            # e.g.  [name='Don't show this again']  →  [name="Don't show this again"]
            # This applies to both plain CSS attrs and Playwright role attrs like
            # role=checkbox[name='Don't …']
            def _fix_apostrophe_in_attr(m: '_re.Match') -> str:
                full = m.group(0)
                attr = m.group(1)   # e.g. "name"
                val  = m.group(2)   # e.g. "Don't show this again"
                # Use escaped double-quotes so the result is valid inside a
                # double-quoted TS string:  [name=\"Don't...\"]  →  [name="Don't..."]
                fixed = f'[{attr}=\\"{ val }\\"]'
                if fixed != full:
                    logger.info(f"[PostProcess] Fixed apostrophe in attr selector: {full!r} → {fixed!r}")
                return fixed

            loc_content = _re.sub(
                r"\[(\w[\w-]*)\s*=\s*'([^']*'[^']*)'\]",
                _fix_apostrophe_in_attr,
                loc_content
            )
            all_files[loc_path] = loc_content

            # ── 2a-iv. Normalise non-breaking spaces (U+00A0) in attribute selectors ─
            # Browsers store &nbsp; as \u00a0 in the DOM. CSS attribute selectors
            # that use a regular space (U+0020) will NOT match.
            # Replace any \u00a0 inside attribute selector values with a regular space.
            loc_content = _re.sub(
                r'(\[[\w-]+=[\'""][^\'"]*)\u00a0([^\'"]*[\'"])',
                lambda m: m.group(1) + ' ' + m.group(2),
                all_files[loc_path]
            )
            # Repeat until no more NBSP remain (handles multiple in one value)
            while '\u00a0' in loc_content:
                loc_content = loc_content.replace('\u00a0', ' ')
                logger.info("[PostProcess] Removed non-breaking space (\\u00a0) from locator file")
            all_files[loc_path] = loc_content

            # ── 2a-ii-b. Ensure bare XPath strings have the 'xpath=' prefix ────
            # solid_locator_generator Rule 5 (title+inner-text) and any LLM-generated
            # XPath that starts with '//' without 'xpath=' will fail in Playwright.
            # Pattern: property: "//..." or property: '//...' → prepend xpath=
            def _add_xpath_prefix(m: '_re.Match') -> str:
                quote = m.group(1)
                val   = m.group(2)
                fixed = f"xpath={val}"
                logger.info(f"[PostProcess] Added missing xpath= prefix: '{val[:60]}...'" if len(val) > 60 else f"[PostProcess] Added missing xpath= prefix: '{val}'")
                return f"{quote}{fixed}{quote}"

            loc_content = _re.sub(
                r'(["\'])(\/\/[^"\']+)\1',
                _add_xpath_prefix,
                loc_content,
            )
            all_files[loc_path] = loc_content

            # ── 2a-iii. Fix Oracle ADF / colon-in-ID CSS selectors ──────────────
            # CSS #shorthand cannot contain `:` (it's a pseudo-class separator).
            # Oracle ADF IDs like pt1:_UISnvr:0:foo must use [id='...'] syntax.
            # Detect: #word (: word)+ where any post-colon segment starts with
            # a digit, underscore or uppercase letter (NOT a standard pseudo-class).
            def _fix_adf_id(m: '_re.Match') -> str:
                tag    = m.group(1)   # tag prefix, may be empty
                id_val = m.group(2)   # raw ID with colons
                segs   = id_val.split(':')
                is_adf = any(
                    s and (s[0].isdigit() or s[0] == '_' or s[0].isupper())
                    for s in segs[1:]
                )
                if not is_adf:
                    return m.group(0)   # looks like a real pseudo-class, leave alone
                fixed = f"{tag}[id='{id_val}']"
                logger.info(
                    f"[PostProcess] Converted ADF colon-ID: {m.group(0)!r} → {fixed!r}"
                )
                return fixed

            loc_content = _re.sub(
                r'(\w*)#(\w[\w-]*(?::\w[\w-]*)+)',
                _fix_adf_id,
                loc_content
            )
            all_files[loc_path] = loc_content

            has_text_matches = _re.findall(r"""(\w+)\s*:\s*['"]([^'"]*:has-text\([^)]*\)[^'"]*)['"]""", loc_content)
            for loc_name, bad_selector in has_text_matches:
                # Extract the text from :has-text('...')
                text_m = _re.search(r":has-text\(['\"]([^'\"]+)['\"]\)", bad_selector)
                if text_m:
                    replacement = f"text='{text_m.group(1)}'"
                    loc_content = loc_content.replace(bad_selector, replacement)
                    loc_keys[loc_name] = replacement
                    logger.info(f"[PostProcess] Fixed :has-text() in {loc_path}: {loc_name} → {replacement}")
            all_files[loc_path] = loc_content

            # ── 2b. Ensure every locator key exists in page class ────
            missing_keys = []
            for key in loc_keys:
                # Check if the key is declared as a property and initialised in the constructor
                prop_pattern = _re.compile(rf'\b{_re.escape(key)}\s*:\s*Locator\b')
                init_pattern = _re.compile(rf'this\.{_re.escape(key)}\s*=\s*page\.locator\(')
                has_prop = bool(prop_pattern.search(page_content))
                has_init = bool(init_pattern.search(page_content))
                if not has_prop or not has_init:
                    missing_keys.append(key)

            if missing_keys:
                logger.warning(
                    f"[PostProcess] Page class {best_page_path} is missing locators: "
                    f"{missing_keys} — auto-injecting"
                )
                # Determine the locator import alias used in the page file
                import_alias = 'locators'
                alias_m = _re.search(r'import\s+(\w+)\s+from\s+["\']\.\.\/locators\/', page_content)
                if alias_m:
                    import_alias = alias_m.group(1)

                for key in missing_keys:
                    # Add property declaration after last Locator property
                    prop_line = f"  {key}: Locator;"
                    # Find the last existing "xxx: Locator;" line to insert after
                    last_prop = None
                    for m in _re.finditer(r'^(\s+\w+\s*:\s*Locator\s*;)', page_content, _re.MULTILINE):
                        last_prop = m
                    if last_prop:
                        page_content = (
                            page_content[:last_prop.end()] +
                            "\n" + prop_line +
                            page_content[last_prop.end():]
                        )
                    else:
                        # Fallback: insert before constructor
                        ctor_m = _re.search(r'(\n\s+constructor\s*\()', page_content)
                        if ctor_m:
                            page_content = (
                                page_content[:ctor_m.start()] +
                                "\n" + prop_line +
                                page_content[ctor_m.start():]
                            )

                    # Add constructor initialisation
                    init_line = f"    this.{key} = page.locator({import_alias}.{key}).first();"
                    # Find the last "this.xxx = page.locator(..." line
                    last_init = None
                    for m in _re.finditer(r'^(\s+this\.\w+\s*=\s*page\.locator\(.*\);)', page_content, _re.MULTILINE):
                        last_init = m
                    if last_init:
                        page_content = (
                            page_content[:last_init.end()] +
                            "\n" + init_line +
                            page_content[last_init.end():]
                        )
                    else:
                        # Fallback: insert after this.helper line
                        helper_m = _re.search(r'(this\.helper\s*=\s*new\s+HelperClass[^;]*;)', page_content)
                        if helper_m:
                            page_content = (
                                page_content[:helper_m.end()] +
                                "\n" + init_line +
                                page_content[helper_m.end():]
                            )

                    logger.info(f"[PostProcess] Injected '{key}' into {best_page_path}")

            # ── 2c. Ensure all constructor locators use .first() ─────
            # Match: this.xxx = page.locator(yyy); (without .first())
            page_content = _re.sub(
                r'(this\.\w+\s*=\s*page\.locator\([^)]+\))(?!\.first\(\))\s*;',
                r'\1.first();',
                page_content
            )

            # ── 2d. Fix apostrophes in single-quoted CSS attr values in page file ─
            # Use \" so it's valid inside a double-quoted TS string
            page_content = _re.sub(
                r"\[(\w[\w-]*)\s*=\s*'([^']*'[^']*)'\]",
                lambda m: f'[{m.group(1)}=\\"{m.group(2)}\\"]',
                page_content
            )

            # ── 2d-ii. Fix Oracle ADF colon-in-ID in page files ─────────────────
            page_content = _re.sub(
                r'(\w*)#(\w[\w-]*(?::\w[\w-]*)+)',
                _fix_adf_id,
                page_content
            )

            all_files[best_page_path] = page_content

        # ── 3. Sanitize spec files — remove JSON imports, boilerplate tests, bad .ts imports ──
        for fpath, content in list(all_files.items()):
            norm = fpath.replace('\\', '/')
            if not (norm.startswith('tests/') or '/tests/' in norm):
                continue

            original = content

            # 3a. Remove JSON data imports (e.g. import testData from '../data/x.json')
            content = _re.sub(
                r"import\s+\w+\s+from\s+['\"]\.\.\/data\/[^'\"]+\.json(?:\.ts)?['\"];?\s*\n?",
                "",
                content
            )
            if content != original:
                logger.warning(f"[PostProcess] Removed forbidden JSON import from {fpath}")

            # 3b. Remove generic boilerplate test blocks:
            #   test('... - Happy Path', ...)
            #   test('... - Data Driven Test', ...)
            #   test('... - Error Validation', ...)
            #   test('... - Error Scenarios', ...)
            boilerplate_pattern = _re.compile(
                r"  test\(['\"][^'\"]*\s*[-–]\s*(?:Happy Path|Data Driven Test|Error Validation|Error Scenarios)['\"]"
                r".*?^\s{2}\}\);\s*\n?",
                _re.DOTALL | _re.MULTILINE
            )
            before = content
            content = boilerplate_pattern.sub("", content)
            if content != before:
                logger.warning(f"[PostProcess] Removed boilerplate test block(s) from {fpath}")

            # 3c. Remove .ts extension from page/locator imports
            content = _re.sub(
                r'(from\s+["\'])(\.\.\/(?:pages|locators|tests)[^"\']+)(\.ts)(["\'])',
                lambda m: f"{m.group(1)}{m.group(2)}{m.group(4)}",
                content
            )

            # 3d. Normalise testSetup import:
            #   - '../testSetup' or '../testSetup.ts'  →  './testSetup'
            #   - './testSetup.ts'                     →  './testSetup'
            #   - Strip 'expect' (only 'test' is needed from testSetup)
            def _fix_testsetup(m: '_re.Match') -> str:
                named = m.group(1)          # e.g. '{ test, expect }'
                quote = m.group(2)
                # Always use same-directory relative path, no .ts
                fixed_path = './testSetup'
                # Remove ', expect' or 'expect,' or standalone 'expect' from named imports
                named = _re.sub(r',\s*expect\b', '', named)
                named = _re.sub(r'\bexpect\b,?\s*', '', named)
                named = named.strip()
                logger.info(f"[PostProcess] Normalised testSetup import in {fpath}: {named}")
                return f"import {named} from {quote}{fixed_path}{quote};"

            content = _re.sub(
                r"import\s+(\{[^}]+\})\s+from\s+(['\"])(?:\.{1,2}[/\\][^'\"]*)?[Tt]est[Ss]etup(?:\.ts)?['\"];?",
                _fix_testsetup,
                content
            )

            # 3e. Fix apostrophes inside single-quoted CSS attribute values in spec code
            # Use \" so the result is valid inside a double-quoted TS string
            content = _re.sub(
                r"\[(\w[\w-]*)\s*=\s*'([^']*'[^']*)'\]",
                lambda m: f'[{m.group(1)}=\\"{m.group(2)}\\"]',
                content
            )

            # 3f. Coerce dataRow values to string in .fill() calls so numeric test
            #     data (e.g. employee IDs, phone numbers) doesn't cause
            #     "expected string, got number" from Playwright's fill().
            #     .fill(dataRow['x'])        →  .fill(String(dataRow['x']))
            #     .fill(dataRow["x"])        →  .fill(String(dataRow["x"]))
            #     Already-wrapped calls are left unchanged.
            content = _re.sub(
                r'\.fill\(\s*(?!String\()dataRow(\[[^\]]+\])\s*\)',
                lambda m: f'.fill(String(dataRow{m.group(1)}))',
                content
            )

            if content != original:
                all_files[fpath] = content

        return all_files

    def _merge_locator_content(self, existing_content: str, new_content: str, existing_locators: Set[str]) -> str:
        """Merge new locators into existing locator file, skipping duplicates."""
        
        def _normalize_selector(sel: str) -> str:
            """Normalize selector for comparison: unify quotes, strip whitespace."""
            return sel.strip().replace("'", '"').replace("\\\"", '"').lower()
        
        # Extract existing selector VALUES to detect duplicate selectors with different names
        existing_selector_values = set()
        for line in existing_content.split('\n'):
            match = re.match(r'\s*\w+:\s*[\'"](.+?)[\'"],?\s*$', line)
            if match:
                existing_selector_values.add(_normalize_selector(match.group(1)))
        
        # Extract new locators from generated content
        new_locator_lines = []
        for line in new_content.split('\n'):
            match = re.match(r'\s*(\w+):\s*([\'"](.+?)[\'"]),?\s*$', line)
            if match:
                locator_key = match.group(1)
                selector_value = match.group(3).strip() if match.group(3) else ""
                
                # Skip if key already exists
                if locator_key in existing_locators or locator_key == 'locators':
                    logger.info(f"[Merge] Skipping duplicate locator key: {locator_key}")
                    continue
                
                # Skip if selector value already exists under a different name
                if selector_value and _normalize_selector(selector_value) in existing_selector_values:
                    logger.info(f"[Merge] Skipping duplicate selector value for {locator_key}: {selector_value}")
                    continue
                
                # Ensure the line ends with a comma
                stripped = line.rstrip().rstrip(',')
                new_locator_lines.append(stripped + ',')
                logger.info(f"[Merge] Adding new locator: {locator_key}")
            else:
                # Also check lines with non-standard format (e.g. key: value)
                simple_match = re.match(r'\s*(\w+):\s*(.+),?', line)
                if simple_match:
                    locator_key = simple_match.group(1)
                    if locator_key not in existing_locators and locator_key != 'locators':
                        stripped = line.rstrip().rstrip(',')
                        new_locator_lines.append(stripped + ',')
                        logger.info(f"[Merge] Adding new locator (simple match): {locator_key}")
                    else:
                        logger.info(f"[Merge] Skipping duplicate locator: {locator_key}")
        
        if not new_locator_lines:
            logger.info("[Merge] No new locators to add")
            return existing_content
        
        # Insert new locators before closing brace, ensuring proper comma syntax
        lines = existing_content.split('\n')
        insert_index = -1
        for i in range(len(lines) - 1, -1, -1):
            if '};' in lines[i]:
                insert_index = i
                break
        
        if insert_index > 0:
            # Ensure the last existing locator line before `};` has a trailing comma
            for j in range(insert_index - 1, -1, -1):
                stripped = lines[j].rstrip()
                if stripped and not stripped.startswith('//') and not stripped.startswith('/*'):
                    if re.search(r'[\'"\w]\s*$', stripped) and not stripped.endswith(','):
                        lines[j] = stripped + ','
                        logger.info(f"[Merge] Added missing trailing comma to line {j + 1}")
                    break
            
            lines[insert_index:insert_index] = new_locator_lines
            return '\n'.join(lines)
        
        return existing_content
    
    def _merge_page_content(self, existing_content: str, new_content: str, existing_methods: Set[str]) -> str:
        """Merge new locator properties, constructor inits, and methods into existing page file."""

        merged = existing_content

        # ── 1. Extract new locator properties + constructor inits from new_content ──
        new_props: Dict[str, str] = {}          # key → "  keyName: Locator;"
        new_inits: Dict[str, str] = {}          # key → "    this.keyName = page.locator(...);"
        new_method_blocks: list = []

        # Extract properties declared in new_content
        for m in re.finditer(r'^(\s+(\w+)\s*:\s*Locator\s*;)', new_content, re.MULTILINE):
            new_props[m.group(2)] = m.group(1)

        # Extract constructor init lines from new_content
        for m in re.finditer(
            r'^(\s+this\.(\w+)\s*=\s*page\.locator\([^)]+\)(?:\.first\(\))?\s*;)',
            new_content, re.MULTILINE
        ):
            init_line = m.group(1)
            key = m.group(2)
            # Ensure .first() is present
            if '.first()' not in init_line:
                init_line = re.sub(r'(page\.locator\([^)]+\))\s*;', r'\1.first();', init_line)
            new_inits[key] = init_line

        # ── 2. Determine what already exists in merged content ──────────────
        existing_prop_keys = set()
        for m in re.finditer(r'\b(\w+)\s*:\s*Locator\b', merged):
            existing_prop_keys.add(m.group(1))

        existing_init_keys = set()
        for m in re.finditer(r'this\.(\w+)\s*=\s*page\.locator\(', merged):
            existing_init_keys.add(m.group(1))

        # ── 3. Inject missing property declarations ─────────────────────────
        props_to_add = {k: v for k, v in new_props.items() if k not in existing_prop_keys}
        if props_to_add:
            # Find the last "xxx: Locator;" line to insert after
            last_prop_match = None
            for m in re.finditer(r'^(\s+\w+\s*:\s*Locator\s*;)', merged, re.MULTILINE):
                last_prop_match = m
            if last_prop_match:
                insert_pos = last_prop_match.end()
                insert_text = "\n" + "\n".join(props_to_add.values())
                merged = merged[:insert_pos] + insert_text + merged[insert_pos:]
                logger.info(f"[PageMerge] Injected properties: {list(props_to_add.keys())}")
            else:
                # Fallback: insert before constructor
                ctor_m = re.search(r'(\n\s+constructor\s*\()', merged)
                if ctor_m:
                    insert_text = "\n".join(props_to_add.values()) + "\n"
                    merged = merged[:ctor_m.start()] + "\n" + insert_text + merged[ctor_m.start():]
                    logger.info(f"[PageMerge] Injected properties (before ctor): {list(props_to_add.keys())}")

        # ── 4. Inject missing constructor init lines ────────────────────────
        inits_to_add = {k: v for k, v in new_inits.items() if k not in existing_init_keys}
        if inits_to_add:
            # Find the last "this.xxx = page.locator(...);" line
            last_init_match = None
            for m in re.finditer(
                r'^(\s+this\.\w+\s*=\s*page\.locator\([^)]+\)(?:\.first\(\))?\s*;)',
                merged, re.MULTILINE
            ):
                last_init_match = m
            if last_init_match:
                insert_pos = last_init_match.end()
                insert_text = "\n" + "\n".join(inits_to_add.values())
                merged = merged[:insert_pos] + insert_text + merged[insert_pos:]
                logger.info(f"[PageMerge] Injected constructor inits: {list(inits_to_add.keys())}")
            else:
                # Fallback: insert after this.helper line
                helper_m = re.search(r'(this\.helper\s*=\s*new\s+HelperClass[^;]*;)', merged)
                if helper_m:
                    insert_pos = helper_m.end()
                    insert_text = "\n" + "\n".join(inits_to_add.values())
                    merged = merged[:insert_pos] + insert_text + merged[insert_pos:]
                    logger.info(f"[PageMerge] Injected constructor inits (after helper): {list(inits_to_add.keys())}")

        # ── 5. Merge new async methods (existing logic) ─────────────────────
        lines = new_content.split('\n')
        i = 0
        while i < len(lines):
            line = lines[i]
            match = re.match(r'\s*async\s+(\w+)\s*\(', line)
            if match:
                method_name = match.group(1)
                if method_name not in existing_methods:
                    method_lines = [line]
                    i += 1
                    brace_count = line.count('{') - line.count('}')
                    while i < len(lines) and brace_count > 0:
                        method_lines.append(lines[i])
                        brace_count += lines[i].count('{') - lines[i].count('}')
                        i += 1
                    new_method_blocks.append('\n'.join(method_lines))
                    logger.info(f"[PageMerge] Adding new method: {method_name}")
                else:
                    logger.info(f"[PageMerge] Skipping duplicate method: {method_name}")
            i += 1

        if new_method_blocks:
            merged_lines = merged.split('\n')
            insert_index = -1
            for idx in range(len(merged_lines) - 1, -1, -1):
                if re.match(r'^}\s*$', merged_lines[idx]):
                    insert_index = idx
                    break
            if insert_index > 0:
                for method_block in new_method_blocks:
                    merged_lines.insert(insert_index, '')
                    merged_lines.insert(insert_index + 1, method_block)
                    insert_index += 2
                merged = '\n'.join(merged_lines)

        return merged
    
    @staticmethod
    def persist_payload(framework: FrameworkProfile, payload: Dict[str, List[Dict[str, str]]]) -> List[Path]:
        written_paths: List[Path] = []
        root_resolved = framework.root.resolve()
        for files in payload.values():
            for file_obj in files:
                rel_path = Path(file_obj["path"])
                target = (framework.root / rel_path).resolve()
                if os.path.commonpath([root_resolved, target]) != str(root_resolved):
                    raise ValueError(f"Attempted to write outside repo root: {rel_path}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(file_obj["content"], encoding="utf-8")
                written_paths.append(target)
        return written_paths

    @staticmethod
    def push_changes(framework: FrameworkProfile, branch: str, commit_msg: str) -> bool:
        return push_to_git(str(framework.root), branch=branch, commit_msg=commit_msg)


def initialise_agentic_state() -> Dict[str, Any]:
    return {
        "active": False,
        "scenario": "",
        "status": "idle",
        "preview": "",
        "feedback": [],
        "context": {},
        "payload": {},
        "written_files": [],
        "pending_test_ids": [],
        "pending_datasheet_defaults": None,
        "datasheet_values": None,
        "awaiting_datasheet": False,
    }


def interpret_confirmation(text: str) -> bool:
    lowered = text.lower()
    return any(keyword in lowered for keyword in ["confirm", "looks good", "proceed", "go ahead", "approved"])


def interpret_push(text: str) -> bool:
    lowered = text.lower()
    return any(keyword in lowered for keyword in ["push", "commit", "publish", "merge", "deploy"])


def interpret_feedback(text: str) -> bool:
    lowered = text.lower()
    return any(keyword in lowered for keyword in ["feedback", "change", "modify", "update", "adjust", "revise"])
