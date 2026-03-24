import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple, List

logger = logging.getLogger(__name__)

# Note: do not hardcode any example TestCaseID here. We will infer the case id
# from the spec file when available, or use the first credentials row as a
# neutral fallback.


@dataclass
class TrialCredentials:
    base_url: str
    username: str
    password: str


def _extract_titles_from_source(source: str) -> List[str]:
    """Return unique test titles found in a Playwright spec source."""
    titles: List[str] = []
    pattern = re.compile(r"\b(?:run|test)\(\s*['\"]([^'\"]+)['\"]")
    for m in pattern.finditer(source or ""):
        t = m.group(1).strip()
        if t and t not in titles:
            titles.append(t)
    return titles


def _is_id_like(value: str) -> bool:
    # Heuristic for ID-like tokens: contains underscore or all-caps or starts with 'TC'
    if not value:
        return False
    if "_" in value:
        return True
    if value.upper() == value and any(c.isalpha() for c in value):
        return True
    if value.startswith("TC"):
        return True
    return False


def load_trial_credentials(repo_root: Path, case_id: Optional[str] = None) -> Optional[TrialCredentials]:
    """trial_run_config.json is permanently disabled — credentials come from the
    test-data Excel files only.  This function always returns None."""
    logger.info("Trial adapter: trial_run_config.json is disabled; credentials ignored")
    return None


def trial_env_overrides(repo_root: Path, case_id: Optional[str] = None, spec_path: Optional[Path] = None) -> Dict[str, str]:
    """trial_run_config.json is permanently disabled — env overrides are always
    empty.  Credentials and BASE_URL come from .env / test-data Excel only."""
    logger.info("Trial adapter: trial_run_config.json is disabled; no env overrides")
    return {}


def _replace_fill_call(source: str, pattern: str, replacement_value: str) -> Tuple[str, bool]:
    import re

    replaced = False

    def _replacer(match: "re.Match[str]") -> str:
        nonlocal replaced
        replaced = True
        prefix = match.group(1)
        suffix = match.group(2)
        original_value = match.group(0)
        new_value_json = json.dumps(replacement_value)
        result = f"{prefix}{new_value_json}{suffix}"
        
        # Add a 10-second wait after fill to see the value
        result_with_wait = result + "\n      await page.waitForTimeout(10000); // Wait 10s to see filled value"
        
        # Log the replacement for debugging (both print and logger)
        msg = (
            f"[TrialAdapter] Replacing fill call:\n"
            f"  Original: {original_value.strip()}\n"
            f"  Pattern: {pattern}\n"
            f"  Replacement value: {replacement_value}\n"
            f"  JSON-encoded: {new_value_json}\n"
            f"  Result: {result.strip()}\n"
            f"  Added 10s wait after fill"
        )
        print(msg)
        logger.info(msg)
        
        return result_with_wait

    updated = re.sub(pattern, _replacer, source, count=1)
    return updated, replaced


def _adjust_mfa_sequence(source: str) -> Tuple[str, bool]:
    import re

    changed = False

    replacements = [
        (
            r"(\s*)await\s+flow\.enterPasscode\.click\(\);\s*\n",
            "Trial adapter: user handles the MFA prompt manually during trial runs.",
        ),
        (
            r"(\s*)await\s+flow\.enterPasscode\.fill\([^;]*\);\s*\n",
            "Trial adapter: user enters the MFA passcode manually during trial runs.",
        ),
        (
            r"(\s*)await\s+flow\.verify\.click\(\);\s*\n",
            "Trial adapter: user submits verification manually during trial runs.",
        ),
    ]

    updated = source
    for pattern, message in replacements:
        def _replacer(match: "re.Match[str]") -> str:
            nonlocal changed
            changed = True
            indent = match.group(1)
            return f"{indent}// {message}\n"

        updated = re.sub(pattern, _replacer, updated, count=1)

    return updated, changed


def _inject_sign_in_pause(source: str) -> Tuple[str, bool]:
    import re

    if "page.waitForTimeout(90000)" in source:
        return source, False

    pattern = r"(await\s+flow\.signIn\.click\(\);\s*\n)"
    injected = False

    def _replacer(match: "re.Match[str]") -> str:
        nonlocal injected
        injected = True
        return (
            f"{match.group(1)}      // Trial adapter: wait 90s to allow manual MFA passcode entry\n"
            "      await page.waitForTimeout(90000);\n"
        )

    updated = re.sub(pattern, _replacer, source, count=1)
    return updated, injected


def _ensure_navigation(source: str, base_url: str) -> Tuple[str, bool]:
    if "page.goto(" in source:
        return source, False
    marker = "    flow = new PageObject(page);"
    if marker not in source:
        return source, False
    navigation_line = f"    await page.goto({json.dumps(base_url)}, {{ waitUntil: 'load' }});"
    updated = source.replace(marker, f"{marker}\n{navigation_line}", 1)
    return updated, True


def _add_login_page_wait(source: str) -> Tuple[str, bool]:
    """Add a 20-second wait after navigation to login page to see what values are being filled."""
    import re
    
    # Add wait after page.goto
    if "page.goto(" in source and "await page.waitForTimeout(20000); // Wait to see login page" not in source:
        pattern = r"(await\s+page\.goto\([^;]+;\s*\n)"
        
        def _replacer(match: "re.Match[str]") -> str:
            return f"{match.group(1)}    await page.waitForTimeout(20000); // Wait 20s to see login page and filled values\n"
        
        updated = re.sub(pattern, _replacer, source, count=1)
        if updated != source:
            logger.info("[TrialAdapter] Added 20s wait after page.goto to inspect login page")
            print("[TrialAdapter] Added 20s wait after page.goto to inspect login page")
            return updated, True
    
    return source, False


def _replace_apply_data_credentials(
    source: str,
    username: str,
    password: str,
) -> Tuple[str, bool]:
    """Replace applyData() calls that target username/password fields with direct
    .fill() calls using trial credentials.

    Generated specs use the pattern:
        await pageObject.applyData(dataRow, ['UsernameInput'], 0);
    This reads from an Excel file, but during trial runs we need to inject
    hardcoded credentials instead.  We detect the call by the key names
    passed in the array argument and replace the whole statement.
    """
    import re

    changed = False
    updated = source

    # --- username --------------------------------------------------------
    # Match:  await <obj>.applyData(dataRow, ['<key containing user/email/login>'], ...)
    user_pattern = re.compile(
        r"([ \t]*)await\s+([\w]+)\.applyData\("
        r"\s*\w+\s*,\s*\["
        r"\s*['\"]([^'\"]*(?:user|email|login)[^'\"]*)['\"]\s*"
        r"\]\s*(?:,\s*\d+)?\s*\);",
        re.IGNORECASE,
    )
    m = user_pattern.search(updated)
    if m:
        indent = m.group(1)
        obj_name = m.group(2)
        matched_key = m.group(3)
        # Derive the locator property name: 'UsernameInput' → 'usernameInput'
        prop = matched_key[0].lower() + matched_key[1:] if matched_key else 'usernameInput'
        replacement = (
            f"{indent}await {obj_name}.{prop}.fill({json.dumps(username)});\n"
            f"{indent}await page.waitForTimeout(2000); // Trial: see filled username"
        )
        updated = updated[:m.start()] + replacement + updated[m.end():]
        changed = True
        msg = (
            f"[TrialAdapter] Replaced applyData (key='{matched_key}') with "
            f"{obj_name}.{prop}.fill(<username>)"
        )
        logger.info(msg)
        print(msg)

    # --- password --------------------------------------------------------
    pass_pattern = re.compile(
        r"([ \t]*)await\s+([\w]+)\.applyData\("
        r"\s*\w+\s*,\s*\["
        r"\s*['\"]([^'\"]*(?:pass|pwd)[^'\"]*)['\"]\s*"
        r"\]\s*(?:,\s*\d+)?\s*\);",
        re.IGNORECASE,
    )
    m = pass_pattern.search(updated)
    if m:
        indent = m.group(1)
        obj_name = m.group(2)
        matched_key = m.group(3)
        prop = matched_key[0].lower() + matched_key[1:] if matched_key else 'passwordInput'
        replacement = (
            f"{indent}await {obj_name}.{prop}.fill({json.dumps(password)});\n"
            f"{indent}await page.waitForTimeout(2000); // Trial: see filled password"
        )
        updated = updated[:m.start()] + replacement + updated[m.end():]
        changed = True
        msg = (
            f"[TrialAdapter] Replaced applyData (key='{matched_key}') with "
            f"{obj_name}.{prop}.fill(<password>)"
        )
        logger.info(msg)
        print(msg)

    return updated, changed


def _inject_mfa_pause_after_signin(source: str) -> Tuple[str, bool]:
    """Inject a 90-second pause after any sign-in / submit button click to allow
    manual MFA entry during trial runs.

    Matches patterns like:
        await pageObj.signInButton.click();
        await pageObj.submitButton.click();  (only in sign-in context)
    """
    import re

    if "page.waitForTimeout(90000)" in source:
        return source, False

    # Match signInButton.click() (any object prefix)
    pattern = re.compile(
        r"([ \t]*await\s+\w+\.signInButton\.click\(\);)\s*\n"
    )
    m = pattern.search(source)
    if not m:
        return source, False

    indent = re.match(r"([ \t]*)", m.group(1)).group(1)
    pause_block = (
        f"\n{indent}// Trial adapter: wait 90s to allow manual MFA passcode entry\n"
        f"{indent}await page.waitForTimeout(90000);\n"
    )
    updated = source[:m.end()] + pause_block + source[m.end():]
    logger.info("[TrialAdapter] Injected 90s MFA pause after signInButton.click()")
    print("[TrialAdapter] Injected 90s MFA pause after signInButton.click()")
    return updated, True


def _fix_data_path_handling(source: str) -> Tuple[str, bool]:
    """Data path handling is now correct in generated code - no fixes needed."""
    # The generated code correctly uses path.join(__dirname, '../data') to construct data directory paths
    # Datasheet names should not include 'data/' prefix
    return source, False


def _fix_readexcel_call_params(source: str) -> Tuple[str, bool]:
    """Fix wrong readExcelData parameter order and wrong testmanager column lookups.

    Generated scripts sometimes use:
      - testRow?.['DataIDColumn'] instead of testRow?.['IDName']
      - testRow?.['DataSheetTab'] instead of testRow?.['SheetTab']
      - readExcelData(filePath, idColumn, refId, sheetTab)  <-- WRONG ORDER
    Correct form: readExcelData(filePath, sheetTab, refId, idColumn)
    """
    changed = False
    updated = source

    # Fix wrong testmanager column names
    if "testRow?.['DataIDColumn']" in updated:
        updated = updated.replace("testRow?.['DataIDColumn']", "testRow?.['IDName']")
        changed = True
        logger.info("[TrialAdapter] Fixed DataIDColumn → IDName in testmanager lookup")
        print("[TrialAdapter] Fixed DataIDColumn → IDName in testmanager lookup")

    if "testRow?.['DataSheetTab']" in updated:
        updated = updated.replace("testRow?.['DataSheetTab']", "testRow?.['SheetTab']")
        changed = True
        logger.info("[TrialAdapter] Fixed DataSheetTab → SheetTab in testmanager lookup")
        print("[TrialAdapter] Fixed DataSheetTab → SheetTab in testmanager lookup")

    # Fix wrong readExcelData parameter order:
    # Wrong: readExcelData(dataFilePath, dataIdColumn, <refId>, dataSheetTab)
    # Right: readExcelData(dataFilePath, dataSheetTab, <refId>, dataIdColumn)
    pattern = re.compile(
        r'readExcelData\(\s*(\w+)\s*,\s*(dataIdColumn)\s*,\s*(\w+)\s*,\s*(dataSheetTab)\s*\)'
    )
    if pattern.search(updated):
        updated = pattern.sub(
            r'readExcelData(\1, dataSheetTab, \3, dataIdColumn)', updated
        )
        changed = True
        logger.info("[TrialAdapter] Fixed readExcelData parameter order (idColumn,refId,sheetTab → sheetTab,refId,idColumn)")
        print("[TrialAdapter] Fixed readExcelData parameter order (idColumn,refId,sheetTab → sheetTab,refId,idColumn)")

    return updated, changed


def _inject_parallel_data_resolver(source: str) -> Tuple[str, bool]:
    """Inject parallel data resolver logic into test script."""
    import re
    
    # Check if already injected
    if "ParallelData" in source or "rawReferenceId" in source:
        return source, False
    
    # Find the dataReferenceId assignment - match actual code format
    pattern = r"(const dataReferenceId = String\(testRow\?\?\.\.\['ReferenceID'\] \?\? ''\)\.trim\(\) \|\| defaultReferenceId;)"
    
    if not re.search(pattern, source):
        return source, False
    
    # Inline resolver without external import
    replacement = (
        "const rawReferenceId = String(testRow?.['ReferenceID'] ?? '').trim() || defaultReferenceId;\n"
        "    const dataReferenceId = (() => {\n"
        "      if (!rawReferenceId.includes(',')) return rawReferenceId;\n"
        "      const ids = rawReferenceId.split(',').map(id => id.trim()).filter(id => id);\n"
        "      const workerIndex = testinfo.parallelIndex ?? 0;\n"
        "      const assignedId = ids[workerIndex % ids.length];\n"
        "      console.log(`[ParallelData] Worker ${workerIndex} assigned: ${assignedId} from [${ids.join(', ')}]`);\n"
        "      return assignedId;\n"
        "    })();"
    )
    
    updated = re.sub(pattern, replacement, source)
    changed = updated != source
    
    if changed:
        logger.info("[TrialAdapter] Injected inline parallel data resolver")
        print("[TrialAdapter] Injected inline parallel data resolver")
    
    return updated, changed


def adapt_spec_content_for_trial(source: str, repo_root: Path) -> Tuple[str, bool]:
    """Return transformed spec content for trial run; bool indicates change."""
    logger.info("[TrialAdapter] ===== Starting spec adaptation for trial run =====")
    print("\n[TrialAdapter] ===== Starting spec adaptation for trial run =====")

    # Always apply data-loading fixes regardless of credentials
    source, excel_fixed = _fix_readexcel_call_params(source)
    changed_any_pre = excel_fixed

    credentials = load_trial_credentials(repo_root)
    if not credentials:
        logger.info("[TrialAdapter] No credentials found, skipping credential adaptation")
        print("[TrialAdapter] No credentials found, skipping credential adaptation")
        return source, changed_any_pre

    updated = source
    changed_any = changed_any_pre
    
    # Fix import paths - remove .ts extensions
    import_pattern = r"from\s+['\"]([^'\"]+)\.ts['\"];?"
    if re.search(import_pattern, updated):
        updated = re.sub(import_pattern, r"from '\1';", updated)
        changed_any = True
        logger.info("[TrialAdapter] Removed .ts extensions from imports")
        print("[TrialAdapter] Removed .ts extensions from imports")
    
    # Remove imports for non-existent files
    import re
    lines = updated.split('\n')
    filtered_lines = []
    for line in lines:
        # Skip imports for login.page, home.page, and other common non-existent pages
        # Match both with and without .ts extension
        if re.search(r"import.*from\s+['\"][^'\"]*/(login\.page|home\.page|LoginPage|HomePage)(\.ts)?['\"];", line):
            logger.info(f"[TrialAdapter] Removed non-existent import: {line.strip()}")
            print(f"[TrialAdapter] Removed non-existent import: {line.strip()}")
            changed_any = True
            continue
        filtered_lines.append(line)
    updated = '\n'.join(filtered_lines)

    # Inject per-file Playwright settings to disable tracing and avoid artifact collisions
    try:
        should_inject_settings = True
        # If the file already sets test.use with trace/outputDir, skip injection
        if re.search(r"\btest\.use\s*\(\s*\{[^{]*trace\s*:\s*'", updated):
            should_inject_settings = False
        if re.search(r"\btest\.use\s*\(\s*\{[^{]*outputDir\s*:\s*", updated):
            should_inject_settings = False
        if should_inject_settings:
            settings_block = (
                "import { test } from '@playwright/test';\n"
                "const __trialRef = (process.env.DATA_REFERENCE_ID || process.env.REFERENCE_ID || '').trim();\n"
                "const __trialRunLabel = (__trialRef || `run-${Date.now()}`);\n"
                "test.use({ trace: 'off', outputDir: `test-results/tmp-${__trialRunLabel}` });\n"
                "console.log(`[EnvRef] Effective ReferenceID: ${__trialRef || '(empty)'} | outputDir=test-results/tmp-${__trialRunLabel}`);\n"
            )
            updated = settings_block + "\n" + updated
            changed_any = True
            logger.info("[TrialAdapter] Injected test.use({ trace: 'off', outputDir }) to stabilize trial runs")
            print("[TrialAdapter] Injected test.use({ trace: 'off', outputDir }) to stabilize trial runs")
    except Exception:
        # Non-fatal: continue without injection
        pass
    
    # Ensure env-provided ReferenceID takes precedence over any workerIndex-based selection inside tmp specs.
    try:
        helper_fn = (
            "function __trialRefOverride(v){ try { const e=(process.env.DATA_REFERENCE_ID||process.env.REFERENCE_ID||'').trim(); return e||v; } catch { return v; } }\n"
        )
        if "__trialRefOverride" not in updated:
            updated = helper_fn + updated
            changed_any = True
        # Common patterns to override: dataReferenceId assignment and 'assigned' selection variables
        before = updated
        updated = re.sub(r"(\b(?:const|let|var)\s+dataReferenceId\s*=\s*)([^;]+);", r"\\1__trialRefOverride(\\2);", updated)
        updated = re.sub(r"(\b(?:const|let|var)\s+assigned\s*=\s*)([^;]+);", r"\\1__trialRefOverride(\\2);", updated)
        updated = re.sub(r"(\b(?:const|let|var)\s+assignedId\s*=\s*)([^;]+);", r"\\1(__trialRef || __trialRefOverride(\\2));", updated)
        if updated != before:
            changed_any = True
            logger.info("[TrialAdapter] Wrapped ReferenceID selection with env override (__trialRefOverride)")
            print("[TrialAdapter] Wrapped ReferenceID selection with env override (__trialRefOverride)")
    except Exception:
        pass

    # ── Pattern 0: Replace applyData() calls for credential fields ──────
    # New-style generated specs use applyData(dataRow, ['UsernameInput'], 0)
    # instead of direct .fill() calls.  Convert these to .fill(credential).
    logger.info("[TrialAdapter] Attempting to replace applyData credential calls...")
    print("\n[TrialAdapter] Attempting to replace applyData credential calls...")
    updated, apply_user_changed = _replace_apply_data_credentials(
        updated, credentials.username, credentials.password
    )
    if apply_user_changed:
        changed_any = True
        logger.info("[TrialAdapter] applyData credential replacement: True")
        print("[TrialAdapter] applyData credential replacement: True")

    # Inject MFA pause after sign-in button click
    updated, mfa_pause_changed = _inject_mfa_pause_after_signin(updated)
    if mfa_pause_changed:
        changed_any = True

    # More flexible patterns that match any locator name with .fill()
    # Pattern 1: Try specific flow.userName / flow.password first
    logger.info("[TrialAdapter] Attempting to replace username fill call (flow.userName)...")
    print("\n[TrialAdapter] Attempting to replace username fill call (flow.userName)...")
    updated, user_changed = _replace_fill_call(
        updated,
        r"(await\s+flow\.userName\.fill\()\s*(?:['\"].*?['\"])(\);)",
        credentials.username,
    )
    logger.info(f"[TrialAdapter] Username replaced: {user_changed}")
    print(f"[TrialAdapter] Username replaced: {user_changed}")
    
    logger.info("[TrialAdapter] Attempting to replace password fill call (flow.password)...")
    print("\n[TrialAdapter] Attempting to replace password fill call (flow.password)...")
    updated, pass_changed = _replace_fill_call(
        updated,
        r"(await\s+flow\.password\.fill\()\s*(?:['\"].*?['\"])(\);)",
        credentials.password,
    )
    logger.info(f"[TrialAdapter] Password replaced: {pass_changed}")
    print(f"[TrialAdapter] Password replaced: {pass_changed}")

    # Pattern 2: If not found, try generic patterns for username-like and password-like fields
    if not user_changed:
        logger.info("[TrialAdapter] Trying generic username patterns (user|username|userid|email|login)...")
        print("\n[TrialAdapter] Trying generic username patterns...")
        # Match any .fill() where the locator name contains user/username/userid/email/login
        updated, user_changed = _replace_fill_call(
            updated,
            r"(await\s+(?:flow|page|locators|\w+)\.(?:user|username|userName|userid|userId|email|login|emailPhone)[^.]*\.fill\()\s*(?:['\"].*?['\"])(\);)",
            credentials.username,
        )
        logger.info(f"[TrialAdapter] Generic username replaced: {user_changed}")
        print(f"[TrialAdapter] Generic username replaced: {user_changed}")
    
    if not pass_changed:
        logger.info("[TrialAdapter] Trying generic password patterns (password|pwd|pass)...")
        print("\n[TrialAdapter] Trying generic password patterns...")
        updated, pass_changed = _replace_fill_call(
            updated,
            r"(await\s+(?:flow|page|locators)\.(?:password|pwd|pass)[^.]*\.fill\()\s*(?:['\"].*?['\"])(\);)",
            credentials.password,
        )
        logger.info(f"[TrialAdapter] Generic password replaced: {pass_changed}")
        print(f"[TrialAdapter] Generic password replaced: {pass_changed}")

    # Pattern 3: If still not found, try to find ANY .fill() calls and log them
    if not (user_changed or pass_changed):
        logger.warning("[TrialAdapter] No username/password fields found with standard patterns!")
        print("\n[TrialAdapter] WARNING: No username/password fields found!")
        print("[TrialAdapter] Searching for all .fill() calls in the script...")
        
        import re
        # More comprehensive pattern to match various fill call formats
        fill_patterns = [
            r"await\s+([^\s]+)\.fill\([^)]*\);",  # await locator.fill()
            r"await\s+page\.locator\([^)]+\)\.fill\([^)]*\);",  # await page.locator().fill()
            r"await\s+page\.getBy[A-Z][a-z]+\([^)]+\)\.fill\([^)]*\);",  # await page.getByRole().fill()
        ]
        
        all_fills = []
        for pattern in fill_patterns:
            fills = re.findall(pattern, source, re.IGNORECASE)
            all_fills.extend(fills)
        
        if all_fills:
            logger.info(f"[TrialAdapter] Found {len(all_fills)} .fill() calls:")
            print(f"[TrialAdapter] Found {len(all_fills)} .fill() calls:")
            unique_fills = list(set(all_fills))[:10]  # Convert set to list before slicing
            for i, locator in enumerate(unique_fills, 1):  # Show first 10 unique
                logger.info(f"  {i}. {locator}.fill()")
                print(f"  {i}. {locator}.fill()")
        else:
            # No .fill() calls found - show sample of the script to debug
            logger.info("[TrialAdapter] No .fill() calls found in script")
            print("[TrialAdapter] No .fill() calls found in script")
            print("\n[TrialAdapter] Showing first 30 lines of script for debugging:")
            lines = source.split('\n')[:30]
            for i, line in enumerate(lines, 1):
                print(f"  {i}: {line}")
        
        # Return without changes since we couldn't find login fields
        return source, False

    if not (user_changed or pass_changed):
        # No login steps detected; nothing to adapt.
        return source, False

    changed_any |= user_changed or pass_changed

    updated, nav_changed = _ensure_navigation(updated, credentials.base_url)
    changed_any |= nav_changed

    updated, wait_changed = _add_login_page_wait(updated)
    changed_any |= wait_changed

    updated, pause_changed = _inject_sign_in_pause(updated)
    changed_any |= pause_changed

    updated, strip_changed = _adjust_mfa_sequence(updated)
    changed_any |= strip_changed

    updated, data_path_changed = _fix_data_path_handling(updated)
    changed_any |= data_path_changed
    # Removed brute force fix that incorrectly strips 'data/' prefixes from datasheet names
    # The datasheet name should not include 'data/' prefix - the path.join(__dirname, '../data') handles this correctly

    summary = (
        f"\n[TrialAdapter] ===== Adaptation complete =====\n"
        f"[TrialAdapter] Total changes made: {changed_any}\n"
        f"[TrialAdapter] Changes breakdown:\n"
        f"  - Username replaced: {user_changed}\n"
        f"  - Password replaced: {pass_changed}\n"
        f"  - Navigation added: {nav_changed}\n"
        f"  - Login page wait added: {wait_changed}\n"
        f"  - Pause injected: {pause_changed}\n"
        f"  - MFA adjusted: {strip_changed}\n"
        f"  - Data path fixed: {data_path_changed}"
    )
    print(summary)
    logger.info(summary)
    
    if changed_any:
        logger.info("[TrialAdapter] Preview of adapted login section:")
        print("\n[TrialAdapter] Preview of adapted login section:")
        # Find and print the login section
        lines = updated.split('\n')
        for i, line in enumerate(lines):
            if 'userName.fill' in line or 'password.fill' in line:
                start = max(0, i - 2)
                end = min(len(lines), i + 3)
                preview = "\n".join(lines[start:end])
                print(preview)
                logger.info(preview)
                break
    
    return updated, changed_any


def sync_spec_to_refined(
    spec_content: str,
    session_name: str,
    flows_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Parse spec_content for commented/active namedStep calls and sync skipStep
    flags back into the matching .refined.json file.

    This keeps the refined JSON (the self-healer's source of truth) in sync with
    whatever the user has manually commented out in the permanent spec file.

    Returns a dict with keys:
        synced     (bool)   - True if the refined JSON was actually written
        commented  (set)    - step numbers detected as commented-out
        active     (set)    - step numbers detected as active
        json_path  (Path|None) - the refined JSON file that was updated
    """
    result: Dict[str, Any] = {
        "synced": False, "commented": set(), "active": set(), "json_path": None
    }

    if not session_name or not spec_content:
        return result

    # Detect commented-out namedStep lines:
    # //  await namedStep('Step 5 ...
    commented: set = set(re.findall(
        r'//[ \t]*await\s+namedStep\([\'"]Step\s+(\d+)',
        spec_content,
    ))

    # Detect active namedStep lines (not preceded by // on same line):
    # await namedStep('Step 7 ...
    active: set = set(re.findall(
        r'^[ \t]*await\s+namedStep\([\'"]Step\s+(\d+)',
        spec_content,
        re.MULTILINE,
    ))
    # Remove any that also appear commented (safety: multiline can still catch lines
    # where the comment is on a previous line in some edge cases)
    active -= commented

    result["commented"] = commented
    result["active"] = active

    if not commented:
        # Nothing commented out — no sync needed
        logger.debug("[sync_spec] No commented steps detected — skipping sync")
        return result

    # Locate the refined JSON
    if flows_dir is None:
        flows_dir = Path(__file__).resolve().parent / "generated_flows"

    candidates = [
        flows_dir / f"{session_name}.refined.json",
        flows_dir / f"{session_name}-{session_name}.refined.json",
    ]
    # Also glob for partial matches like  av-inv-av_inv.refined.json
    for g in flows_dir.glob("*.refined.json"):
        if session_name.replace("-", "_") in g.stem or session_name.replace("_", "-") in g.stem:
            if g not in candidates:
                candidates.append(g)

    json_path: Optional[Path] = None
    for c in candidates:
        if c.exists():
            json_path = c
            break

    if json_path is None:
        logger.warning("[sync_spec] No refined JSON found for session '%s'", session_name)
        return result

    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("[sync_spec] Could not read refined JSON %s: %s", json_path, exc)
        return result

    changed = False
    for step in data.get("steps", []):
        step_num = str(step.get("step", ""))
        assert_cfg = step.setdefault("assertConfig", {})

        if step_num in commented:
            if not assert_cfg.get("skipStep"):
                assert_cfg["skipStep"] = True
                changed = True
                logger.info("[sync_spec] step %s → skipStep=true (commented in spec)", step_num)

        elif step_num in active:
            if assert_cfg.get("skipStep"):
                assert_cfg["skipStep"] = False
                changed = True
                logger.info("[sync_spec] step %s → skipStep=false (active in spec)", step_num)

    if changed:
        json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info(
            "[sync_spec] Wrote %s  (commented=%s, active=%s)",
            json_path.name, commented, active,
        )
        result["synced"] = True
        result["json_path"] = json_path
    else:
        logger.debug("[sync_spec] refined JSON already up-to-date — no write needed")

    return result


def prepare_trial_spec_path(spec_path: Path, repo_root: Path) -> Tuple[Path, Optional[Callable[[], None]]]:
    """Return a spec path to execute for trial runs; optionally provides cleanup callback."""
    try:
        original = spec_path.read_text(encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Trial adapter: failed to read spec %s (%s)", spec_path, exc)
        return spec_path, None

    adapted, changed = adapt_spec_content_for_trial(original, repo_root)
    if not changed:
        return spec_path, None

    temp_dir = spec_path.parent
    try:
        fd, temp_path_str = tempfile.mkstemp(
            prefix=spec_path.stem + "_trial_",
            suffix=".spec.ts",
            dir=temp_dir,
        )
        os.close(fd)
        temp_path = Path(temp_path_str)
        temp_path.write_text(adapted, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Trial adapter: failed to write adapted spec for %s (%s)", spec_path, exc)
        return spec_path, None

    def _cleanup() -> None:
        try:
            temp_path.unlink(missing_ok=True)  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001
            logger.debug("Trial adapter: failed to remove temp spec %s", temp_path)

    return temp_path, _cleanup
