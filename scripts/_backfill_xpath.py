"""Back-fill assertConfig.xpath for all solidLocator steps in a refined JSON."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.generators.solid_locator_generator import generate_solid_locator

path = Path(r"c:\Users\2218532\PycharmProjects\mcp_integration\app\generated_flows\inv009-inv009.refined.json")
with open(path, encoding="utf-8") as f:
    data = json.load(f)

updated = 0
for step in data.get("steps", []):
    cfg = step.get("assertConfig") or {}
    pref = cfg.get("locatorPreference", "")
    if pref == "solidLocator":
        sel = generate_solid_locator(step)
        cfg["xpath"] = sel or ""
        step["assertConfig"] = cfg
        print(f"Step {step['step']:>2}: {sel}")
        updated += 1
    else:
        # Ensure field exists for non-solid steps
        if "xpath" not in cfg:
            cfg["xpath"] = ""
            step["assertConfig"] = cfg

with open(path, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2, ensure_ascii=False)
print(f"\nUpdated {updated} solidLocator steps in {path.name}")
