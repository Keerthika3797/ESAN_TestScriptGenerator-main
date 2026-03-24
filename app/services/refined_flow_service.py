"""Service functions for processing recorder sessions and refined flow ingestion."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from ..recorder.recorder_auto_ingest import auto_refine_and_ingest


@dataclass
class RecorderSessionResult:
    """Normalized result for recorder session finalisation."""

    session_dir: Path
    listing: Dict[str, Any]
    metadata: Optional[Dict[str, Any]]
    warnings: list[str]
    auto_ingest_status: str
    auto_ingest_result: Optional[Dict[str, Any]]
    auto_ingest_error: Optional[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sessionDir": str(self.session_dir),
            "listing": self.listing,
            "metadata": self.metadata,
            "warnings": self.warnings,
            "autoIngest": {
                "status": self.auto_ingest_status,
                "result": self.auto_ingest_result,
                "error": self.auto_ingest_error,
            },
        }


def validate_metadata_xpaths(session_dir: Path) -> Dict[str, Any]:
    """Run XPath validation/update for the given recorder session."""
    from app.xpathvalidator.xpath_service import XPathService

    service = XPathService("recordings")
    test_name = session_dir.name
    return service.process_steps_file(test_name)


def load_recorder_metadata(
    session_dir: Path,
    attempts: int = 15,
    delay: float = 0.5,
) -> Optional[Dict[str, Any]]:
    """Best-effort load of Playwright recorder metadata.json."""
    metadata_path = session_dir / "metadata.json"

    for _ in range(max(attempts, 1)):
        if metadata_path.exists():
            try:
                data = json.loads(metadata_path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    print(f"[ERROR] metadata.json contains {type(data).__name__}, expected dict")
                    raise ValueError(
                        f"metadata.json must contain a JSON object, got {type(data).__name__}"
                    )
                return data
            except json.JSONDecodeError as e:
                print(f"[ERROR] JSON decode error while reading metadata.json: {e}")
                time.sleep(delay)
                continue
            except Exception as e:
                print(f"[ERROR] Failed to read metadata.json: {e}")
                time.sleep(delay)
                continue

        time.sleep(delay)

    return None


def scan_session_directory(session_dir: Path) -> Dict[str, Any]:
    """Collect a lightweight summary of recorder session artefacts."""
    summary: Dict[str, Any] = {
        "exists": False,
        "top_level": [],
        "dom_files": 0,
        "screenshot_files": 0,
    }

    if not session_dir.exists():
        return summary

    summary["exists"] = True

    try:
        summary["top_level"] = sorted(p.name for p in session_dir.iterdir())
    except Exception:
        summary["top_level"] = []

    dom_dir = session_dir / "dom"
    if dom_dir.exists():
        summary["dom_files"] = len(list(dom_dir.glob("*.html")))

    shots_dir = session_dir / "screenshots"
    if shots_dir.exists():
        summary["screenshot_files"] = len(list(shots_dir.glob("*.png")))

    return summary


def metadata_has_updated_xpaths(metadata: Optional[Dict[str, Any]]) -> bool:
    """
    Check whether metadata contains at least one non-empty XPath.
    This confirms metadata was updated with XPath information before ingest.
    """
    if not metadata or not isinstance(metadata, dict):
        return False

    actions = metadata.get("actions") or []
    if not isinstance(actions, list):
        return False

    for action in actions:
        if not isinstance(action, dict):
            continue

        xpath = (
            ((action.get("element") or {}).get("selector") or {}).get("xpath")
            or ""
        )
        if str(xpath).strip():
            return True

    return False


def finalize_recorder_session(
    session_dir: Path,
    metadata: Optional[Dict[str, Any]] = None,
) -> RecorderSessionResult:
    """Prepare recorder session artefacts and run XPath validation before auto refine + ingest."""
    listing = scan_session_directory(session_dir)
    warnings: list[str] = []

    if metadata is None:
        metadata = load_recorder_metadata(session_dir)

    auto_status = "skipped"
    auto_result: Optional[Dict[str, Any]] = None
    auto_error: Optional[str] = None

    if not metadata:
        if listing["exists"]:
            warnings.append(
                "Recorder metadata.json missing; available artefacts: "
                + ", ".join(listing.get("top_level", []) or [])
            )
        else:
            warnings.append("Recorder session directory not found.")

        return RecorderSessionResult(
            session_dir=session_dir,
            listing=listing,
            metadata=None,
            warnings=warnings,
            auto_ingest_status=auto_status,
            auto_ingest_result=auto_result,
            auto_ingest_error=auto_error,
        )

    options = metadata.get("options") or {}
    artifacts = metadata.get("artifacts") or {}
    missing_parts: list[str] = []

    if options.get("captureDom") and not listing.get("dom_files"):
        missing_parts.append("DOM snapshots")
    if options.get("captureScreenshots") and not listing.get("screenshot_files"):
        missing_parts.append("screenshots")
    if options.get("recordTrace") and not artifacts.get("trace"):
        missing_parts.append("trace.zip")
    if options.get("recordHar") and not artifacts.get("har"):
        missing_parts.append("network.har")

    if missing_parts:
        warnings.append("Missing artefacts: " + ", ".join(missing_parts))

    try:
        print(f"[Finalize] Starting XPath validation for session: {session_dir.name}")
        validation_result = validate_metadata_xpaths(session_dir)

        status = str(validation_result.get("status", "")).lower()
        if status == "success":
            print(f"[Finalize] XPath validation success for session: {session_dir.name}")
        else:
            print(f"[Finalize] XPath validation failed for session: {session_dir.name}")
            raise RuntimeError(f"XPath validation failed for session {session_dir.name}")

        print(f"[Finalize] Reloading metadata after XPath validation for session: {session_dir.name}")
        metadata = load_recorder_metadata(session_dir, attempts=5, delay=0.2)

        if not metadata:
            raise RuntimeError(f"metadata.json could not be reloaded after validation for session {session_dir.name}")

        if not metadata_has_updated_xpaths(metadata):
            raise RuntimeError(
                f"metadata.json does not contain updated XPath values after validation for session {session_dir.name}"
            )

        print(f"[Finalize] Metadata updated successfully for session: {session_dir.name}")

        print(f"[Finalize] Starting auto refine + ingest for session: {session_dir.name}")
        auto_result = auto_refine_and_ingest(str(session_dir), metadata)
        auto_status = "success"
        print(f"[Finalize] Auto-ingest success for session: {session_dir.name}")

    except Exception as exc:  # noqa: BLE001
        import traceback

        auto_status = "error"
        auto_error = str(exc)

        traceback_str = traceback.format_exc()
        print(f"[ERROR] Auto-ingest failed for session {session_dir.name}: {exc}")
        print(f"[ERROR] Traceback:\n{traceback_str}")

        warnings.append(f"Auto refine ingest failed: {exc}")

    return RecorderSessionResult(
        session_dir=session_dir,
        listing=listing,
        metadata=metadata,
        warnings=warnings,
        auto_ingest_status=auto_status,
        auto_ingest_result=auto_result,
        auto_ingest_error=auto_error,
    )