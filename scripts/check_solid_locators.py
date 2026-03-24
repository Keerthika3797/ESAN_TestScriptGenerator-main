"""
Quick sanity-check: generate solid locators for every step in a refined flow JSON
and print a detailed table showing which rule fired.

Usage (from the repo root, with the venv active):
    python scripts/check_solid_locators.py
    python scripts/check_solid_locators.py app/generated_flows/invqa-invqa.refined.json
    python scripts/check_solid_locators.py app/generated_flows/oracle345-oracle345.refined.json
"""
import json
import sys
from pathlib import Path

# Ensure repo root is on the path regardless of where the script lives
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.generators.solid_locator_generator import (
    generate_solid_locator_explained,
    _extract_id_from_html,
    _locator_stability,
)

flow_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("app/generated_flows/av-inv-av_inv.refined.json")

if not flow_path.exists():
    print(f"ERROR: file not found: {flow_path}")
    sys.exit(1)

with open(flow_path, encoding="utf-8") as f:
    flow = json.load(f)

steps = flow.get("steps") or []
print(f"\nFlow : {flow_path.name}")
print(f"Steps: {len(steps)}\n")

STAB_ICON = {"high": "✓", "medium": "~", "low": "✗"}
W_STEP = 4; W_ACTION = 6; W_RULE = 14; W_HTMLID = 46; W_CSS = 46

header = (
    f"{'#':>{W_STEP}}  {'Action':<{W_ACTION}}  {'St':<2}  "
    f"{'Rule':<{W_RULE}}  {'HTML id (extracted)':<{W_HTMLID}}  "
    f"{'CSS (raw)':<{W_CSS}}  Solid Locator"
)
sep = "-" * len(header)
print(header)
print(sep)

for s in steps:
    step_num = s.get("step", "?")
    action   = (s.get("action") or "click")[:W_ACTION]
    cfg      = s.get("assertConfig") or {}
    skip     = cfg.get("skipStep", False)
    element  = s.get("element") or {}
    html     = element.get("html") or ""
    sel      = element.get("selector") or {}
    css_raw  = (sel.get("css") or "")[:W_CSS]
    html_id  = _extract_id_from_html(html) or "—"

    if skip:
        locator, rule = "// skipped", "skip"
        stability     = "low"
    else:
        locator, rule = generate_solid_locator_explained(s)
        stability     = _locator_stability(locator)

    icon = STAB_ICON.get(stability, "?")
    print(
        f"{step_num:>{W_STEP}}  {action:<{W_ACTION}}  {icon:<2}  "
        f"{rule:<{W_RULE}}  {html_id:<{W_HTMLID}}  "
        f"{css_raw:<{W_CSS}}  {locator}"
    )

print(sep)
print(
    "\nRule legend:\n"
    "  jet-pipe      CSS with | → CSS descendant  (#foo|input → #foo input)\n"
    "  html-id→xpath HTML id= with colon → xpath=//*[@id=\"...\"]\n"
    "  html-id→css   HTML id= clean (no colon) → #id\n"
    "  aria-label    [aria-label='...']  (input actions)\n"
    "  automation-id [data-automation-id='...']\n"
    "  byRole        role=tag[name='...']\n"
    "  text-xpath    xpath=//tag[@class='x' and text()='...']  or  xpath=//tag[text()='...']\n"
    "  css-id→xpath  CSS #id with ADF colon → xpath (no HTML id present)\n"
    "  clean-css     raw CSS, no colons/pipes\n"
    "  xpath         xpath= fallback\n"
)
