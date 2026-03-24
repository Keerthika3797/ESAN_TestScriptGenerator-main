"""Flow Review Router — step-level locator & assertion review before script generation.

Endpoints:
  GET  /api/flows/{flow_id}/steps   — return steps from the refined JSON for the review UI
  POST /api/flows/{flow_id}/review  — write assertConfig back to the refined JSON per step
"""
from __future__ import annotations

import glob
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import jwt_required
from ...generators.solid_locator_generator import generate_solid_locator_option

router = APIRouter(prefix="/api/flows", tags=["flow-review"], dependencies=[Depends(jwt_required)])
logger = logging.getLogger(__name__)

_GENERATED_FLOWS_DIR = Path(__file__).resolve().parents[3] / "app" / "generated_flows"


# ── helpers ───────────────────────────────────────────────────────────────────

def _find_refined_json(flow_id: str) -> Path:
    """Locate the .refined.json file for a given flow_id (session name)."""
    patterns = [
        str(_GENERATED_FLOWS_DIR / f"{flow_id}.refined.json"),
        str(_GENERATED_FLOWS_DIR / f"{flow_id}-{flow_id}.refined.json"),
        str(_GENERATED_FLOWS_DIR / f"{flow_id}-*.refined.json"),
        str(_GENERATED_FLOWS_DIR / f"*-{flow_id}.refined.json"),
    ]
    for pattern in patterns:
        matches = glob.glob(pattern)
        if matches:
            return Path(matches[0])
    raise HTTPException(status_code=404, detail=f"No refined JSON found for flow '{flow_id}'")


def _extract_automation_id(html: str) -> Optional[str]:
    m = re.search(r'data-automation-id=["\']([^"\']+)["\']', html or "")
    return m.group(1) if m else None


def _build_selector_options(element: Dict[str, Any]) -> List[Dict[str, str]]:
    """Build ONLY the selector options that actually exist in the recorded JSON.

    Priority (most stable first):
      byRole > byLabel > byTestId > automationId > byText > css > xpath
    """
    if not element:
        return []

    opts: List[Dict[str, str]] = []
    pw = (element.get("selector") or {}).get("playwright") or {}
    css = (element.get("selector") or {}).get("css") or ""
    xpath = (element.get("selector") or {}).get("xpath") or ""
    html = element.get("html") or ""
    auto_id = _extract_automation_id(html)

    if pw.get("byRole", "").strip():
        opts.append({"value": "byRole",       "label": "getByRole",      "code": pw["byRole"],       "stability": "high"})
    if pw.get("byLabel", "").strip():
        opts.append({"value": "byLabel",      "label": "getByLabel",     "code": pw["byLabel"],      "stability": "high"})
    if pw.get("byTestId", "").strip():
        opts.append({"value": "byTestId",     "label": "getByTestId",    "code": pw["byTestId"],     "stability": "high"})
    if auto_id:
        opts.append({"value": "automationId", "label": "automation-id",  "code": f'locator(\'[data-automation-id="{auto_id}"]\')', "stability": "high"})
    if pw.get("byText", "").strip():
        opts.append({"value": "byText",       "label": "getByText",      "code": pw["byText"],       "stability": "medium"})
    if css.strip():
        opts.append({"value": "css",          "label": "CSS",            "code": f"locator('{css}')", "stability": "low"})
    if xpath.strip():
        opts.append({"value": "xpath",        "label": "XPath",          "code": f"locator('{xpath}')", "stability": "low"})

    return opts


# ── Pydantic models ───────────────────────────────────────────────────────────

class AssertConfig(BaseModel):
    skipStep: bool = False
    isAssertion: bool = False
    locatorPreference: str = ""   # key: byRole | byLabel | byTestId | byText | automationId | css | xpath | solidLocator
    xpath: str = ""               # pre-computed selector (set when locatorPreference == solidLocator; "" for all others)
    testDataKey: Optional[str] = ""
    matchType: Optional[str] = "containsText"  # containsText | hasText | toBeVisible
    description: Optional[str] = ""


class StepReview(BaseModel):
    step: int
    assertConfig: AssertConfig


class StepReviewRequest(BaseModel):
    flowId: str
    reviews: List[StepReview]


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/{flow_id}/steps")
async def get_flow_steps(flow_id: str) -> Dict[str, Any]:
    """Return steps from the refined JSON enriched with available selector options."""
    flow_path = _find_refined_json(flow_id)
    try:
        with open(flow_path, encoding="utf-8") as f:
            flow_data = json.load(f)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to read flow JSON: {exc}")

    steps = flow_data.get("steps") or []
    enriched = []
    for s in steps:
        element = s.get("element") or {}
        selector_options = _build_selector_options(element)

        # Prepend the Python-generated "solid" locator option (deterministic, no LLM)
        solid_opt = generate_solid_locator_option(s)
        if solid_opt:
            selector_options.insert(0, solid_opt)

        # Auto-pick best locator if assertConfig not yet set
        existing_cfg = s.get("assertConfig") or {}
        if not existing_cfg.get("locatorPreference") and selector_options:
            # Default to highest stability option
            best = next((o for o in selector_options if o["stability"] == "high"), selector_options[0])
            existing_cfg["locatorPreference"] = best["value"]

        enriched.append({
            "step":            s.get("step"),
            "action":          s.get("action", "click"),
            "visibleText":     s.get("visibleText") or "",
            "pageTitle":       s.get("pageTitle") or "",
            "pageUrl":         s.get("pageUrl") or "",
            "selectorOptions": selector_options,
            "assertConfig":    existing_cfg,
        })

    return {
        "flowId":  flow_id,
        "flowPath": str(flow_path),
        "steps":   enriched,
    }


@router.post("/{flow_id}/review")
async def save_step_reviews(flow_id: str, request: StepReviewRequest) -> Dict[str, Any]:
    """Write assertConfig back into the refined JSON for each reviewed step."""
    flow_path = _find_refined_json(flow_id)
    try:
        with open(flow_path, encoding="utf-8") as f:
            flow_data = json.load(f)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to read flow JSON: {exc}")

    review_map: Dict[int, Dict[str, Any]] = {
        r.step: r.assertConfig.dict() for r in request.reviews
    }

    # Build a quick step-number → step-data map so we can pass the full step
    # to generate_solid_locator when locatorPreference == solidLocator.
    step_data_map: Dict[int, Dict[str, Any]] = {
        s["step"]: s for s in (flow_data.get("steps") or []) if "step" in s
    }

    patched: List[int] = []
    for step in flow_data.get("steps") or []:
        step_num = step.get("step")
        if step_num in review_map:
            cfg = review_map[step_num]
            if cfg.get("locatorPreference") == "solidLocator":
                # Compute and persist the XPath now so the script generator
                # can use it directly without recomputing (and so LLM is
                # told to use this exact value, never regenerate it).
                from ...generators.solid_locator_generator import generate_solid_locator
                full_step = {**step, "assertConfig": cfg}   # merge for generator context
                solid_sel = generate_solid_locator(full_step)
                cfg["xpath"] = solid_sel or ""
                logger.info(
                    f"[FlowReview] Step {step_num}: solidLocator → {cfg['xpath']!r}"
                )
            else:
                # Clear any previously stored xpath when preference changes away from solidLocator
                cfg["xpath"] = ""
            step["assertConfig"] = cfg
            patched.append(step_num)
        elif "assertConfig" not in step:
            step["assertConfig"] = {"skipStep": False, "isAssertion": False, "xpath": ""}

    try:
        with open(flow_path, "w", encoding="utf-8") as f:
            json.dump(flow_data, f, indent=2, ensure_ascii=False)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to write flow JSON: {exc}")

    logger.info(f"[FlowReview] Patched {len(patched)} steps in {flow_path.name}")
    return {"status": "saved", "flowId": flow_id, "patchedSteps": patched}
