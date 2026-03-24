"""
Self-Healing Trial Executor with MCP Integration
Automatically detects and fixes errors during trial runs with up to 5 retry attempts.
"""
import re
import json
from pathlib import Path
from typing import Tuple, Dict, Any, Optional, List
from .executor import run_trial_in_framework
from .core.llm_client_copilot import CopilotClient
import logging

logger = logging.getLogger(__name__)


class SelfHealingTrialExecutor:
    """Executes trial runs with automatic error detection and self-healing."""
    
    MAX_RETRIES = 5
    # Errors that are transient (e.g. floating overlay from prior step) —
    # no code change needed; closing and relaunching the browser in a fresh
    # subprocess clears the DOM state so the overlay is gone on next attempt.
    RELAUNCH_ERRORS = {"pointer_intercept"}
    MAX_RELAUNCH_RETRIES = 3

    ERROR_PATTERNS = {
        "import_error": r"(Cannot find module|Module not found|is not a constructor|Cannot use import statement)",
        "export_error": r"(is not a constructor|has no exported member|does not provide an export)",
        # strict_mode_violation MUST come before locator_error and page_closed —
        # the log contains 'waiting for locator' AND 'strict mode violation';
        # we want the more-specific pattern to win.
        "strict_mode_violation": r"(strict mode violation.*resolved to \d+ elements)",
        # Must be checked BEFORE locator_error — Playwright prints "waiting for locator"
        # in its call log even when the real failure is a closed page context.
        "page_closed": r"Target page, context or browser has been closed",
        # Must be checked BEFORE locator_error — element is found/visible but a floating
        # overlay (notification, dialog, spinner) intercepts pointer events.
        # Fix: add { force: true } to the .click() call so Playwright dispatches
        # the event directly to the target element, bypassing the overlay check.
        "pointer_intercept": r"intercepts pointer events",
        "locator_error": r"(locator.*not found|element.*not found|selector.*not found|Timeout.*exceeded|locator\.waitFor.*Timeout|waiting for locator)",
        "data_file_error": r"(Data file not found|ENOENT.*\.xlsx)",
        "type_error": r"(TypeError:|Type '.*' is not assignable to type)",
        "syntax_error": r"(SyntaxError:|Unexpected token)",
        "missing_method": r"(is not a function|Cannot read property.*of undefined)",
        "compilation_error": r"(TSError:|TS\d+:)",
    }
    
    def __init__(self, llm_client: Optional[CopilotClient] = None, recorder_metadata: Optional[Dict[str, Any]] = None):
        """Initialize with optional LLM client and recorder metadata for fixes."""
        self.llm = llm_client or CopilotClient(temperature=0.1)
        self.fix_history: List[Dict[str, Any]] = []
        self.files_fixed_this_run: List[str] = []  # Track which files were fixed
        self.recorder_metadata = recorder_metadata or {}  # Store recorder data for locator fixes
        self.tried_locators: Dict[str, List[str]] = {}  # Track which locators we've tried for each failing selector
    
    def execute_with_retry(
        self,
        script_content: str,
        framework_root: Path,
        headed: bool = True,
        env_overrides: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Execute trial with automatic error detection and self-healing.
        
        Returns:
            Dict with keys: success, logs, attempts, fixes_applied, final_content
        """
        logger.info("[Self-Healing] ========== STARTING SELF-HEALING EXECUTION ==========")
        logger.info(f"[Self-Healing] Framework root: {framework_root}")
        logger.info(f"[Self-Healing] Recorder metadata available: {self.recorder_metadata is not None}")
        if self.recorder_metadata:
            actions_count = len(self.recorder_metadata.get('actions', []))
            logger.info(f"[Self-Healing] Recorder has {actions_count} actions")
        
        current_content = script_content
        attempt = 0
        all_logs = []
        fixes_applied = []
        self.files_fixed_this_run = []  # Reset for this execution
        
        try:
            while attempt < self.MAX_RETRIES:
                attempt += 1
                logger.info(f"[Self-Healing] ========== ATTEMPT {attempt}/{self.MAX_RETRIES} ==========")
                
                # Run trial
                try:
                    success, logs = run_trial_in_framework(
                        current_content,
                        framework_root,
                        headed=headed,
                        env_overrides=env_overrides
                    )
                except Exception as e:
                    logger.error(f"[Self-Healing] Exception during trial execution: {e}", exc_info=True)
                    logs = f"Trial execution exception: {e}"
                    success = False
                
                all_logs.append(f"\n{'='*80}\nATTEMPT {attempt}\n{'='*80}\n{logs}")
                
                if success:
                    logger.info(f"[Self-Healing] ✓ Success on attempt {attempt}")
                    return {
                        "success": True,
                        "logs": "\n".join(all_logs),
                        "attempts": attempt,
                        "fixes_applied": fixes_applied,
                        "final_content": current_content,
                    }
                
                logger.info(f"[Self-Healing] ✗ Attempt {attempt} failed, analyzing error...")
                
                # Detect error type
                error_type, error_details = self._detect_error(logs)
                
                if not error_type:
                    logger.warning(f"[Self-Healing] Unknown error type, cannot auto-fix")
                    logger.warning(f"[Self-Healing] Logs sample: {logs[:1000]}")
                    break
                
                logger.info(f"[Self-Healing] Detected error type: {error_type}")
                logger.info(f"[Self-Healing] Error match: {error_details.get('match', 'N/A')[:200]}")

                # Transient errors — the fix is simply closing the current browser
                # process and relaunching from scratch.  Each call to
                # run_trial_in_framework already spawns a new subprocess / browser
                # context, so the overlay that caused the intercept will be gone.
                if error_type in self.RELAUNCH_ERRORS:
                    relaunch_count = sum(
                        1 for f in fixes_applied if f.get("fix_type") == "relaunch"
                    )
                    if relaunch_count >= self.MAX_RELAUNCH_RETRIES:
                        logger.warning(
                            f"[Self-Healing] Max relaunch retries ({self.MAX_RELAUNCH_RETRIES}) reached "
                            f"for transient error '{error_type}' — stopping"
                        )
                        break
                    logger.info(
                        f"[Self-Healing] Transient overlay error — closing browser and relaunching "
                        f"(relaunch {relaunch_count + 1}/{self.MAX_RELAUNCH_RETRIES})"
                    )
                    fixes_applied.append({
                        "attempt": attempt,
                        "error_type": error_type,
                        "error_details": error_details,
                        "fix_description": "Browser closed and relaunched — transient overlay cleared by fresh session",
                        "fix_type": "relaunch",
                        "files_fixed": False,
                        "content_changed": False,
                    })
                    continue  # relaunch — no code changes needed

                # Track if any fix was applied (content OR files)
                pre_fix_files_count = len(self.files_fixed_this_run)
                
                # Attempt fix
                try:
                    fixed_content = self._apply_fix(
                        current_content,
                        error_type,
                        error_details,
                        logs,
                        framework_root
                    )
                except Exception as e:
                    logger.error(f"[Self-Healing] Exception during fix application: {e}", exc_info=True)
                    break
                
                # Check if any fix was applied
                content_changed = (fixed_content != current_content)
                files_fixed = (len(self.files_fixed_this_run) > pre_fix_files_count)
                
                logger.info(f"[Self-Healing] Fix results: content_changed={content_changed}, files_fixed={files_fixed}")
                
                if not content_changed and not files_fixed:
                    logger.warning(f"[Self-Healing] No fix generated (content unchanged, no files fixed), stopping retries")
                    break
                
                # Build fix description
                if files_fixed:
                    new_files = self.files_fixed_this_run[pre_fix_files_count:]
                    fix_description = f"Fixed {len(new_files)} page file(s): {', '.join(new_files)}"
                else:
                    fix_description = self._describe_fix(current_content, fixed_content)
                
                fixes_applied.append({
                    "attempt": attempt,
                    "error_type": error_type,
                    "error_details": error_details,
                    "fix_description": fix_description,
                    "files_fixed": files_fixed,
                    "content_changed": content_changed,
                })
                
                logger.info(f"[Self-Healing] Applied fix: {fix_description}")
                current_content = fixed_content
        
        except Exception as e:
            logger.error(f"[Self-Healing] Fatal exception in retry loop: {e}", exc_info=True)
            all_logs.append(f"\n[Self-Healing] Fatal error: {e}")
        
        # All retries exhausted
        logger.info(f"[Self-Healing] ========== SELF-HEALING COMPLETE: FAILED ==========")
        return {
            "success": False,
            "logs": "\n".join(all_logs),
            "attempts": attempt,
            "fixes_applied": fixes_applied,
            "final_content": current_content,
            "error": "Max retries exceeded without successful execution",
        }
    
    def _detect_error(self, logs: str) -> Tuple[Optional[str], Dict[str, Any]]:
        """Detect error type from logs using regex patterns."""
        logger.info(f"[Self-Healing] Detecting error in logs (length: {len(logs)})")
        
        for error_type, pattern in self.ERROR_PATTERNS.items():
            match = re.search(pattern, logs, re.IGNORECASE)
            if match:
                logger.info(f"[Self-Healing] Matched error pattern: {error_type}")
                # Extract context around error
                lines = logs.split("\n")
                error_line_idx = next(
                    (i for i, line in enumerate(lines) if match.group(0) in line),
                    None
                )
                
                context = []
                if error_line_idx is not None:
                    start = max(0, error_line_idx - 3)
                    end = min(len(lines), error_line_idx + 4)
                    context = lines[start:end]
                
                # Extract file and line number if present
                file_match = re.search(r"at\s+(.*):(\d+):(\d+)", logs)
                
                return error_type, {
                    "match": match.group(0),
                    "context": "\n".join(context),
                    "file": file_match.group(1) if file_match else None,
                    "line": file_match.group(2) if file_match else None,
                }
        
        logger.warning(f"[Self-Healing] No error pattern matched in logs")
        logger.debug(f"[Self-Healing] First 500 chars of logs: {logs[:500]}")
        return None, {}
    
    def _apply_fix(
        self,
        content: str,
        error_type: str,
        error_details: Dict[str, Any],
        full_logs: str,
        framework_root: Path,
    ) -> str:
        """Apply appropriate fix based on error type."""
        
        logger.info(f"[Self-Healing] Applying fix for error_type={error_type}")
        
        # Quick fixes that don't need LLM
        if error_type == "export_error":
            logger.info(f"[Self-Healing] Attempting to fix export error in imported files")
            # First try to fix imported page files
            content, files_fixed = self._fix_export_error_in_imported_files(
                content, error_details, framework_root
            )
            if files_fixed:
                logger.info("[Self-Healing] Fixed export in imported page file(s)")
                return content  # Return same content, but files are fixed
            
            logger.info("[Self-Healing] No files fixed, trying to fix test content itself")
            # Fallback: fix in test content itself (less common)
            return self._fix_export_error(content, error_details)
        
        if error_type == "import_error":
            return self._fix_import_error(content, error_details, framework_root)
        
        # Syntax errors caused by invalid locators (getByTestId in locator strings)
        if error_type == "syntax_error" and ("getByTestId" in full_logs or "getByRole" in full_logs or "getByLabel" in full_logs):
            logger.info("[Self-Healing] Syntax error caused by Playwright method in locator string - treating as locator error")
            return self._fix_locator_error(content, error_details, full_logs, framework_root)
        
        # CSS parse errors in locator files (e.g. pipe | in selector, ADF colon IDs)
        # Triggered by two different message formats:
        #   - Playwright internal: "Unexpected token ... while parsing css selector '...'"
        #   - Browser querySelectorAll: "'...' is not a valid selector"
        # These must fix the locator file directly — NOT go to LLM which would
        # regenerate the whole spec with a broken data-loading pattern.
        _is_css_parse_error = (
            "while parsing css selector" in full_logs
            or "is not a valid selector" in full_logs
        )
        if error_type == "syntax_error" and _is_css_parse_error:
            logger.info("[Self-Healing] CSS parse error in selector — fixing locator file directly")
            return self._fix_css_parse_error(content, error_details, full_logs, framework_root)
        
        if error_type == "page_closed":
            # Browser/page context was closed before the step could run.
            # Common causes: a prior click navigated away / opened a popup and the
            # original page was destroyed.  Route to LLM so it can add popup
            # handling, waitForLoadState, or context.newPage() as needed.
            logger.info("[Self-Healing] Page/context closed — delegating structural fix to LLM")
            return self._llm_fix(content, error_type, error_details, full_logs)

        if error_type == "locator_error" or error_type == "strict_mode_violation":
            return self._fix_locator_error(content, error_details, full_logs, framework_root)
        
        # Data file errors cannot be auto-fixed - skip
        if error_type == "data_file_error":
            logger.warning("[Self-Healing] Data file error cannot be auto-fixed")
            return content
        
        # Complex fixes that need LLM
        return self._llm_fix(content, error_type, error_details, full_logs)
    
    def _fix_export_error(self, content: str, error_details: Dict[str, Any]) -> str:
        """Fix missing export statements in page classes."""
        # Pattern: class ClassName { ... } without export default
        pattern = r"(class\s+(\w+Page)\s*\{[^}]*\})\s*(?!export\s+default)"
        
        def add_export(match):
            class_declaration = match.group(1)
            class_name = match.group(2)
            return f"{class_declaration}\n\nexport default {class_name};"
        
        fixed = re.sub(pattern, add_export, content, flags=re.DOTALL)
        
        # Also check for files that end without export default
        if "class " in fixed and not fixed.strip().endswith(";"):
            # Find last class name
            class_matches = list(re.finditer(r"class\s+(\w+Page)", fixed))
            if class_matches:
                last_class_name = class_matches[-1].group(1)
                if f"export default {last_class_name}" not in fixed:
                    fixed = fixed.rstrip() + f"\n\nexport default {last_class_name};\n"
        
        return fixed
    
    def _fix_export_error_in_imported_files(
        self,
        test_content: str,
        error_details: Dict[str, Any],
        framework_root: Path,
    ) -> Tuple[str, bool]:
        """Fix export errors in imported page files.
        
        Returns:
            (test_content, files_fixed) - test content unchanged, but page files are fixed
        """
        error_msg = error_details.get("match", "")
        logger.info(f"[Self-Healing] Analyzing error message: {error_msg}")
        
        # Extract the problematic import from error message
        # Example: "_WorkdayCollaborativePt10SignInToWorkdayPages.default is not a constructor"
        import_match = re.search(r"_(\w+)Pages?\.default is not a constructor", error_msg)
        if not import_match:
            import_match = re.search(r"_(\w+)\.default is not a constructor", error_msg)
        
        if not import_match:
            logger.warning(f"[Self-Healing] Could not extract class name from error: {error_msg}")
            return test_content, False
        
        class_base = import_match.group(1)
        logger.info(f"[Self-Healing] Detected missing export in class: {class_base}")
        
        # Find the import statement in test content to get file path
        import_pattern = rf"import\s+\w+\s+from\s+['\"]([^'\"]+{class_base}[^'\"]*\.(?:pages?\.)?ts)['\"]"
        import_statement = re.search(import_pattern, test_content, re.IGNORECASE)
        
        if not import_statement:
            logger.warning(f"[Self-Healing] Could not find import statement for {class_base}")
            return test_content, False
        
        relative_path = import_statement.group(1)
        logger.info(f"[Self-Healing] Found import path: {relative_path}")
        
        # Resolve relative path from tests directory
        tests_dir = framework_root / "tests"
        if relative_path.startswith("../"):
            target_file = (tests_dir / relative_path).resolve()
        else:
            target_file = (framework_root / relative_path).resolve()
        
        if not target_file.exists():
            logger.warning(f"[Self-Healing] Page file not found: {target_file}")
            return test_content, False
        
        logger.info(f"[Self-Healing] Fixing page file: {target_file}")
        
        try:
            # Read page file
            page_content = target_file.read_text(encoding="utf-8")
            
            # Fix export
            fixed_content = self._fix_export_error(page_content, error_details)
            
            if fixed_content == page_content:
                logger.warning(f"[Self-Healing] No changes made to {target_file}")
                return test_content, False
            
            # Write fixed content
            target_file.write_text(fixed_content, encoding="utf-8")
            logger.info(f"[Self-Healing] ✓ Fixed export in {target_file.name}")
            
            # Track this file as fixed
            self.files_fixed_this_run.append(target_file.name)
            
            return test_content, True
            
        except Exception as e:
            logger.error(f"[Self-Healing] Failed to fix {target_file}: {e}")
            return test_content, False
    
    def _fix_import_error(
        self,
        content: str,
        error_details: Dict[str, Any],
        framework_root: Path,
    ) -> str:
        """Fix import path issues."""
        error_msg = error_details.get("match", "")
        
        # Check if it's a missing .ts extension
        if "Cannot find module" in error_msg:
            # Add .ts to imports without extensions
            pattern = r"from\s+['\"]([^'\"]+)['\"]"
            
            def fix_import(match):
                import_path = match.group(1)
                # Skip node_modules imports
                if not import_path.startswith('.') and not import_path.startswith('/'):
                    return match.group(0)
                # Skip if already has extension
                if import_path.endswith(('.ts', '.js', '.tsx', '.jsx')):
                    return match.group(0)
                # Add .ts extension
                return f"from '{import_path}.ts'"
            
            content = re.sub(pattern, fix_import, content)
        
        # Fix relative path depth issues
        if "Module not found" in error_msg:
            # This requires checking actual file structure
            pass  # Let LLM handle complex path fixes
        
        return content
    
    def _fix_locator_error(
        self,
        content: str,
        error_details: Dict[str, Any],
        full_logs: str,
        framework_root: Path,
    ) -> str:
        """Fix locator timeout/not found errors using recorder metadata."""
        logger.info("[Self-Healing] Attempting locator fix using recorder metadata")
        
        error_msg = error_details.get("match", "")
        
        # Extract failing locator from error message or logs
        # Use greedy patterns that match until the closing delimiter
        patterns = [
            r"waiting for locator\('(.+?)'\) to",  # waiting for locator('...') to be visible
            r"waiting for locator\(\"(.+?)\"\) to",  # waiting for locator("...") to be visible
            r"locator\('(.+?)'\)\.waitFor",  # locator('...').waitFor
            r'locator\("(.+?)"\)\.waitFor',  # locator("...").waitFor
            r"locator\('(.+?)'\)",  # locator('selector')
            r'locator\("(.+?)"\)',  # locator("selector")
            r"selector:\s*'(.+?)'",  # selector: 'selector'
            r'selector:\s*"(.+?)"',  # selector: "selector"
            r"strict mode violation: locator\('(.+?)'\) resolved",  # strict mode violation
            r'strict mode violation: locator\("(.+?)"\) resolved',  # strict mode violation
            # getByText / getByRole / getByLabel strict mode violations:
            # "strict mode violation: getByText('Payables') resolved to 2 elements"
            r"strict mode violation: getByText\('(.+?)'\) resolved",
            r'strict mode violation: getByText\("(.+?)"\) resolved',
            r"strict mode violation: getByRole\('(.+?)'\) resolved",
            r'strict mode violation: getByRole\("(.+?)"\) resolved',
            r"strict mode violation: getByLabel\('(.+?)'\) resolved",
            r'strict mode violation: getByLabel\("(.+?)"\) resolved',
            # Playwright call-log line when getByText is used: "waiting for getByText('...')"
            r"waiting for getByText\('(.+?)'\)",
            r'waiting for getByText\("(.+?)"\)',
        ]
        
        failing_locator = None
        search_text = error_msg + "\n" + full_logs
        for pattern in patterns:
            match = re.search(pattern, search_text, re.DOTALL)
            if match:
                failing_locator = match.group(1)
                logger.info(f"[Self-Healing] Matched pattern: {pattern}")
                break
        
        if not failing_locator:
            logger.warning("[Self-Healing] Could not extract failing locator from error")
            logger.warning(f"[Self-Healing] Error message: {error_msg[:200]}")
            # Don't fall back to LLM for locator errors - return unchanged
            return content
        
        logger.info(f"[Self-Healing] Extracted failing locator (raw): {failing_locator}")
        
        # Strip backslash escapes from the locator (Playwright error output escapes quotes)
        # e.g. [data-automation-id=\'menuItemTitle\'] → [data-automation-id='menuItemTitle']
        failing_locator = failing_locator.replace("\\'", "'").replace('\\"', '"')
        logger.info(f"[Self-Healing] Normalized failing locator: {failing_locator}")
        
        # Extract step number from error logs (e.g., "Step 3 - Click Sign In button")
        step_number = None
        step_match = re.search(r"Step (\d+) -", search_text)
        if step_match:
            step_number = int(step_match.group(1))
            logger.info(f"[Self-Healing] Detected failing step number: {step_number}")
        
        # For strict mode violations, extract suggested locators from error message
        suggested_locators = []
        if "strict mode violation" in error_msg.lower():
            # Extract getByTestId suggestions: "aka getByTestId('login-button')"
            testid_matches = re.findall(r"getByTestId\('([^']+)'\)", search_text)
            for testid in testid_matches:
                suggested_locators.append(f"getByTestId('{testid}')")
                logger.info(f"[Self-Healing] Found suggested locator from error: getByTestId('{testid}')")

            # Playwright also prints exact-match hints in the "aka" lines, e.g.:
            #   aka getByText('Payables', { exact: true })
            # Extract those and convert to inline locator strings.
            aka_getbytext = re.findall(
                r"aka\s+getByText\('([^']+)',\s*\{\s*exact:\s*true\s*\}\)",
                search_text,
            )
            for txt in aka_getbytext:
                # Prefer xpath with normalize-space over exact getByText to avoid
                # any future strict mode issues on whitespace variants.
                safe = txt.replace("'", "\\'")
                suggested_locators.insert(0, f"xpath=//*[normalize-space()='{safe}']")
                logger.info(
                    "[Self-Healing] Extracted exact-text suggestion from error aka: "
                    "xpath=//*[normalize-space()='%s']", txt
                )
        
        # Get alternative locators from recorder metadata (filtered by step number if available)
        alternatives = self._get_alternative_locators(failing_locator, step_number)

        # For getByText strict mode violations: generate a text-xpath fallback even
        # when recorder_metadata has no matching step (e.g. session mismatch).
        # This uses the failing text directly:  xpath=//*[normalize-space()='Payables']
        # normalize-space() is whitespace-tolerant and avoids CSS class dependency.
        if not alternatives and "strict mode violation" in full_logs and failing_locator:
            safe_txt = failing_locator.replace("'", "\\'")
            text_fallback = f"xpath=//*[normalize-space()='{safe_txt}']"
            # Only add if not already in suggested_locators
            if text_fallback not in suggested_locators:
                suggested_locators.insert(0, text_fallback)
                logger.info(
                    "[Self-Healing] No metadata match — adding text-xpath fallback: %s",
                    text_fallback,
                )

        if not alternatives:
            logger.warning(f"[Self-Healing] No alternatives found for locator: {failing_locator}")
            if self.recorder_metadata:
                actions_count = len(self.recorder_metadata.get('actions', []))
                logger.warning(f"[Self-Healing] Recorder has {actions_count} actions but none match this locator")
            # Don't fall back to LLM - return unchanged
            return content
        
        logger.info(f"[Self-Healing] Found {len(alternatives)} alternative(s)")
        
        # Track which locators we've tried for this selector
        if failing_locator not in self.tried_locators:
            self.tried_locators[failing_locator] = []
        
        # Determine attempt number (1st fail = attempt 1, 2nd fail = attempt 2, etc.)
        attempt_number = len(self.tried_locators[failing_locator]) + 1
        
        # Generate locator variations (order depends on attempt number)
        all_locator_options = self._generate_locator_variations(
            failing_locator, alternatives, suggested_locators, attempt_number
        )
        
        # Pick the next untried locator
        fixed_locator = None
        for option in all_locator_options:
            if option not in self.tried_locators[failing_locator]:
                fixed_locator = option
                self.tried_locators[failing_locator].append(option)
                break
        
        if not fixed_locator:
            logger.warning(f"[Self-Healing] All {len(all_locator_options)} locator variations already tried")
            return content
        
        logger.info(f"[Self-Healing] Trying locator variation {len(self.tried_locators[failing_locator])}/{len(all_locator_options)}: {fixed_locator}")
        
        # Extract property name from error stack trace (e.g., "await homeworkdaypage.homeButton.click()")
        failed_locator_name = None
        property_pattern = r"await\s+\w+page\.(\w+)\.(click|fill|waitFor|check|selectOption)"
        prop_match = re.search(property_pattern, full_logs, re.IGNORECASE)
        if prop_match:
            failed_locator_name = prop_match.group(1)
            logger.info(f"[Self-Healing] Extracted property name from stack trace: {failed_locator_name}")
        
        # Replace locator in page files (not test file)
        success = self._replace_locator_in_pages(
            failing_locator, fixed_locator, framework_root, failed_locator_name
        )
        
        if success:
            logger.info(f"[Self-Healing] ✓ Replaced locator in page files: {failing_locator} -> {fixed_locator}")
            # DIAGNOSTIC: Read back the file to confirm the change persisted
            locators_dir = framework_root / "locators"
            for locator_file in locators_dir.glob("*.ts"):
                content_check = locator_file.read_text(encoding='utf-8')
                if fixed_locator in content_check:
                    logger.info(f"[Self-Healing] ✓ VERIFIED: {locator_file.name} contains new locator: {fixed_locator[:50]}")
                if failing_locator in content_check:
                    logger.warning(f"[Self-Healing] ⚠ WARNING: {locator_file.name} STILL contains old locator: {failing_locator[:50]}")
        else:
            logger.warning("[Self-Healing] ✗ Could not replace locator in page files")

        # --- Fix inline getByText / getByRole / getByLabel calls in the spec ---
        # This handles the case where the spec contains  page.getByText('Payables').click()
        # directly (no locator file involved).  _replace_locator_in_pages won't find it,
        # so we patch the spec content here and return the modified version.
        def _ts_lit(loc: str) -> str:
            """Wrap *loc* in the TS string delimiter that won't break the literal."""
            if '"' in loc and "'" not in loc:
                return f"'{loc}'"
            if "'" in loc and '"' not in loc:
                return f'"{loc}"'
            escaped = loc.replace("'", "\\'")
            return f"'{escaped}'"

        # Strip any erroneous text= wrapper before writing (e.g. text='xpath=...')
        clean_fixed = fixed_locator
        _tw = re.match(r"^text='(.+)'$", clean_fixed.strip(), re.DOTALL)
        if _tw:
            clean_fixed = _tw.group(1)

        escaped_val = re.escape(failing_locator)
        inline_patterns = [
            # page.getByText('Payables')  or  page.getByText('Payables', { exact: true })
            rf"page\.getByText\(['\"]({escaped_val})['\"](\s*,\s*\{{[^}}]*\}})?\)",
            # page.getByText("Payables")
            rf'page\.getByText\("({escaped_val})"(\s*,\s*\{{[^}}]*\}})?\)',
        ]
        new_call = f"page.locator({_ts_lit(clean_fixed)})"
        for pat in inline_patterns:
            new_content, n_subs = re.subn(pat, new_call, content)
            if n_subs:
                content = new_content
                logger.info(
                    "[Self-Healing] ✓ Replaced inline getByText('%s') → %s (%d occurrence(s))",
                    failing_locator, new_call, n_subs,
                )
                break

        return content

    def _fix_css_parse_error(
        self,
        content: str,
        error_details: Dict[str, Any],
        full_logs: str,
        framework_root: Path,
    ) -> str:
        """Fix invalid characters in CSS selectors stored in locator files.

        Handles the common case where a pipe '|' (Playwright's old combinator)
        survived into a CSS selector string, e.g.::

            '#idcs-signin-basic-signin-form-username|input'
            →  '#idcs-signin-basic-signin-form-username input'

        The selector is extracted from the Playwright error message::

            Error: ... Unexpected token "|" while parsing css selector "#id|input"
        """
        bad_sel_m = re.search(r'while parsing css selector "([^"]+)"', full_logs)
        if not bad_sel_m:
            # Browser querySelectorAll format: "'<selector>' is not a valid selector"
            bad_sel_m = re.search(r"'([^']+)' is not a valid selector", full_logs)
        if not bad_sel_m:
            logger.warning("[Self-Healing] CSS parse error: could not extract bad selector from logs")
            return content

        bad_selector = bad_sel_m.group(1)
        # Fix 1: pipe → descendant combinator (space)
        fixed_selector = ' '.join(p.strip() for p in bad_selector.split('|') if p.strip())

        # Fix 2: Oracle ADF colon-in-ID
        # CSS #shorthand treats ':' as pseudo-class separator.
        # ADF IDs like pt1:_UISnvr:0:foo must become [id='pt1:_UISnvr:0:foo'].
        # Distinguishing heuristic: a post-colon segment that starts with a digit,
        # underscore or uppercase letter cannot be a standard CSS pseudo-class.
        def _adf_id_sub(m: re.Match) -> str:
            tag, id_val = m.group(1), m.group(2)
            segs = id_val.split(':')
            is_adf = any(
                s and (s[0].isdigit() or s[0] == '_' or s[0].isupper())
                for s in segs[1:]
            )
            if not is_adf:
                return m.group(0)
            fixed = f"{tag}[id='{id_val}']"
            logger.info(f"[Self-Healing] CSS ADF colon-ID fix: {m.group(0)!r} → {fixed!r}")
            return fixed

        fixed_selector = re.sub(
            r'(\w*)#(\w[\w-]*(?::\w[\w-]*)+)',
            _adf_id_sub,
            fixed_selector,
        )

        if fixed_selector == bad_selector:
            logger.warning(
                f"[Self-Healing] CSS parse error: no known fix for selector: {bad_selector!r}"
            )
            return content

        logger.info(f"[Self-Healing] CSS fix: {bad_selector!r} → {fixed_selector!r}")

        # Update every locator file that contains the bad selector
        loc_dir = framework_root / 'locators'
        if loc_dir.exists():
            for loc_file in sorted(loc_dir.glob('*.ts')):
                try:
                    text = loc_file.read_text(encoding='utf-8')
                    if bad_selector in text:
                        new_text = text.replace(bad_selector, fixed_selector)
                        loc_file.write_text(new_text, encoding='utf-8')
                        self.files_fixed_this_run.append(str(loc_file))
                        logger.info(f"[Self-Healing] ✓ Fixed CSS selector in {loc_file.name}")
                except Exception as exc:
                    logger.warning(f"[Self-Healing] Could not update {loc_file}: {exc}")

        if not self.files_fixed_this_run:
            logger.warning("[Self-Healing] CSS parse error: bad selector not found in any locator file")
        return content  # spec unchanged; locator file(s) are fixed

    def _get_alternative_locators(self, failing_locator: str, step_number: int = None) -> List[Dict[str, Any]]:
        """Extract alternative selectors from recorder metadata.
        
        Args:
            failing_locator: The locator that failed
            step_number: Optional step number to filter actions (prevents using future step locators)
        """
        alternatives = []
        
        if not self.recorder_metadata:
            logger.warning("[Self-Healing] No recorder metadata available")
            return alternatives
        
        # Search through recorder actions for matching selectors
        actions = self.recorder_metadata.get("actions", [])
        
        # NOTE: Step number filtering disabled - step numbers don't map directly to action indices
        # (37 actions for 7 steps means ~5 actions per step, but they're not evenly distributed)
        # Instead, we rely on EXACT selector matching below to avoid false positives
        logger.info(f"[Self-Healing] Searching through all {len(actions)} recorder actions")
        if step_number is not None:
            logger.info(f"[Self-Healing] Current failing step: Step {step_number} (using strict exact matching only)")
        
        # Normalize the failing locator for comparison (already un-escaped by caller)
        failing_normalized = failing_locator.replace('"', "'").replace(" ", "").lower()
        
        # ── Parse Playwright role= engine selectors ──
        # e.g. role=link[name='Steve Morgan'] → role_type='link', role_name='Steve Morgan'
        import re as _re
        role_engine_match = _re.match(
            r"^role=([a-z]+)\[name=['\"](.+?)['\"]\]$", failing_locator, _re.IGNORECASE
        )
        role_type = role_engine_match.group(1).lower() if role_engine_match else None
        role_name = role_engine_match.group(2) if role_engine_match else None
        
        if role_type and role_name:
            logger.info(f"[Self-Healing] Detected Playwright role= engine: role={role_type}, name='{role_name}'")
        
        # ── Parse text= selectors ──
        text_selector_match = _re.match(r"^text=['\"](.+?)['\"]$", failing_locator, _re.IGNORECASE)
        text_selector_value = text_selector_match.group(1) if text_selector_match else None
        
        # ── Parse CSS attribute selectors ──
        # e.g. [data-automation-id='menuItemTitle'] → attr='data-automation-id', value='menuItemTitle'
        # e.g. button[data-automation-id='signInButton'] → tag='button', attr='data-automation-id', value='signInButton'
        css_attr_pairs = _re.findall(r"\[([\w-]+)=['\"]([^'\"]+)['\"]\]", failing_locator)
        if css_attr_pairs:
            logger.info(f"[Self-Healing] Detected CSS attribute selector(s): {css_attr_pairs}")
        
        # ── Extract key attributes from CSS-style failing locator for semantic matching ──
        element_type_match = _re.match(r'^([a-z]+)', failing_locator.lower())
        # Don't treat 'role' or 'text' as HTML element types
        element_type = None
        if element_type_match and element_type_match.group(1) not in ('role', 'text'):
            element_type = element_type_match.group(1)
        
        # Extract semantic keywords (signIn, submit, login, etc.)
        # For role= selectors, use the name part; for CSS, use the whole locator
        if role_name:
            semantic_keywords = _re.findall(r'[a-z]{4,}', role_name.lower())
        elif text_selector_value:
            semantic_keywords = _re.findall(r'[a-z]{4,}', text_selector_value.lower())
        else:
            semantic_keywords = _re.findall(r'[a-z]{4,}', failing_locator.lower())
            # Filter out non-semantic words
            semantic_keywords = [k for k in semantic_keywords if k not in ('role', 'name', 'text', 'data', 'type', 'automation')]
        logger.info(f"[Self-Healing] Semantic keywords from failing locator: {semantic_keywords}")
        
        # ── Map Playwright roles to HTML tags for cross-matching ──
        _role_to_html_tags = {
            'link': ['a'], 'button': ['button', 'input[type="button"]', 'input[type="submit"]'],
            'heading': ['h1', 'h2', 'h3', 'h4', 'h5', 'h6'],
            'textbox': ['input', 'textarea'], 'checkbox': ['input'],
            'radio': ['input'], 'combobox': ['select'],
            'listitem': ['li'], 'list': ['ul', 'ol'],
            'img': ['img'], 'navigation': ['nav'],
            'dialog': ['dialog'], 'tab': ['[role="tab"]'],
            'row': ['tr'], 'cell': ['td', 'th'],
        }
        
        for idx, action in enumerate(actions):
            element = action.get("element", {})
            selector = element.get("selector", {})
            html = element.get("html", "")
            
            # Extract selectors
            css = selector.get("css", "")
            xpath = selector.get("xpath", "")
            playwright = selector.get("playwright", {})
            visible_text = action.get("visibleText", "")
            action_type = action.get("action", "")
            
            # Normalize for comparison
            css_normalized = css.replace('"', "'").replace(" ", "").lower() if css else ""
            xpath_normalized = xpath.replace('"', "'").replace(" ", "").lower() if xpath else ""
            html_lower = html.lower()
            
            # Check if this action matches the failing locator
            is_match = False
            match_reason = ""
            
            # ── 1. Exact or substring CSS/XPath match ──
            if css and (css_normalized == failing_normalized or failing_normalized in css_normalized or css_normalized in failing_normalized):
                is_match = True
                match_reason = "exact CSS match"
            elif xpath and (xpath_normalized == failing_normalized or failing_normalized in xpath_normalized):
                is_match = True
                match_reason = "exact XPath match"
            
            # ── 2. role= engine match against recorder's playwright field ──
            elif role_type and role_name:
                # Recorder playwright field format:
                # {'byRole': "getByRole('link', { name: 'Robert Hsing' })", 'byText': "getByText('Robert Hsing')"}
                pw_by_role = playwright.get('byRole', '') if isinstance(playwright, dict) else ''
                
                # Parse getByRole('link', { name: 'Robert Hsing' }) → role='link', name='Robert Hsing'
                if pw_by_role:
                    role_parse = _re.match(
                        r"getByRole\(['\"](\w+)['\"](?:,\s*\{\s*name:\s*['\"](.+?)['\"]\s*\})?\)",
                        pw_by_role
                    )
                    if role_parse:
                        rec_role = role_parse.group(1).lower()
                        rec_name = role_parse.group(2) or ''
                        
                        # Direct role+name match
                        if rec_role == role_type:
                            if rec_name and role_name.lower() == rec_name.lower():
                                is_match = True
                                match_reason = f"role engine exact: {pw_by_role}"
                            elif rec_name:
                                # Partial/keyword match on name
                                name_keywords = set(_re.findall(r'[a-z]{3,}', role_name.lower()))
                                rec_keywords = set(_re.findall(r'[a-z]{3,}', rec_name.lower()))
                                overlap = name_keywords & rec_keywords
                                if overlap:
                                    is_match = True
                                    match_reason = f"role engine keyword: role={rec_role}, shared={overlap}"
                
                # Match via HTML tag + visible text / aria-label
                if not is_match:
                    expected_tags = _role_to_html_tags.get(role_type, [])
                    tag_in_html = any(f'<{tag}' in html_lower or f'<{tag} ' in html_lower for tag in expected_tags)
                    if tag_in_html:
                        # Check if the name appears in visible text, html, or aria-label
                        name_lower = role_name.lower()
                        if (name_lower in (visible_text or '').lower() or
                            name_lower in html_lower or
                            name_lower in css_normalized):
                            is_match = True
                            match_reason = f"role via HTML tag+name: tags={expected_tags}, name='{role_name}'"
                
                # DISABLED: Fallback is too broad - was matching wrong elements
                # (e.g., matched 'Shankar P R [C]' link when looking for 'Home' link)
                # Only use high-confidence matches above
                # if not is_match and pw_by_role:
                #     role_parse_fb = _re.match(
                #         r"getByRole\(['\"](\w+)['\"]", pw_by_role
                #     )
                #     if role_parse_fb and role_parse_fb.group(1).lower() == role_type:
                #         is_match = True
                #         match_reason = f"same role type fallback: {pw_by_role}"
                
                # Match via visible text alone (role type implied by element)
                if not is_match and visible_text:
                    if role_name.lower() == visible_text.lower().strip():
                        is_match = True
                        match_reason = f"role via exact visible text: '{visible_text}'"
            
            # ── 3. text= selector match (EXACT MATCH ONLY to avoid false positives) ──
            elif text_selector_value:
                # Exact match on visible text (strip whitespace)
                if visible_text and text_selector_value.lower().strip() == visible_text.lower().strip():
                    is_match = True
                    match_reason = f"text selector exact match: '{visible_text}'"
                # Fallback: check if text appears as a complete word in HTML (not substring)
                elif text_selector_value.lower() in html_lower:
                    # Verify it's not a substring (e.g., "Home" in "Home Office")
                    # Check word boundaries
                    import re as _re_text
                    pattern = r'\b' + _re.escape(text_selector_value.lower()) + r'\b'
                    if _re_text.search(pattern, html_lower):
                        is_match = True
                        match_reason = f"text selector word match in HTML: '{text_selector_value}'"
            
            # ── 4. Semantic match: DISABLED to prevent cross-step contamination ──
            # Previously allowed matching based on shared keywords, which caused Step 7's
            # failing locator to match Step 6's "My Org Chart" because they share keywords.
            # Only use exact/high-confidence matches above (1-3, 5).
            
            # ── 5. CSS attribute match against recorder HTML ──
            # For selectors like [data-automation-id='menuItemTitle'], check if any
            # recorder action's HTML contains that exact attribute=value pair
            if not is_match and css_attr_pairs:
                for attr_name, attr_value in css_attr_pairs:
                    # Normalize NBSP (\u00a0) to regular space for comparison — the
                    # DOM may use &nbsp; which browsers parse as \u00a0 while the
                    # generated selector only has regular spaces.
                    attr_value_norm = attr_value.replace('\u00a0', ' ').strip()
                    html_norm = html.replace('\u00a0', ' ').replace('&nbsp;', ' ')
                    # Check HTML for the attribute (handles both quote styles)
                    if (f'{attr_name}="{attr_value_norm}"' in html_norm or
                        f"{attr_name}='{attr_value_norm}'" in html_norm or
                        f'{attr_name}="{attr_value}"' in html or
                        f"{attr_name}='{attr_value}'" in html):
                        is_match = True
                        match_reason = f"CSS attribute match: {attr_name}='{attr_value_norm}' found in HTML"
                        break
                    # Also check if the attribute value appears in the CSS selector from recorder
                    if attr_value_norm.lower() in css_normalized:
                        is_match = True
                        match_reason = f"CSS attribute value match: '{attr_value_norm}' found in recorder CSS"
                        break
            
            # ── 6. Keyword-only match: DISABLED to prevent cross-step contamination ──
            # Was causing Step 7 failures to grab Step 6 locators due to shared keywords
            
            if is_match:
                logger.info(f"[Self-Healing] Match found in action {idx+1} ({action_type}): {match_reason}")
                alt = {
                    "css": css,
                    "xpath": xpath,
                    "html": html,  # FIX: include raw HTML so _generate_locator_variations can extract data-automation-id, data-testid, value etc.
                    "visible_text": visible_text,
                    "playwright": playwright,
                    "action_type": action_type,
                    "timestamp": action.get("timestamp", ""),
                    "page_url": action.get("pageUrl", ""),
                    "match_reason": match_reason,
                }
                
                # Only add if it has at least one non-empty selector
                if any([css, xpath, playwright, visible_text]):
                    alternatives.append(alt)
                    logger.info(f"[Self-Healing]   - CSS: {css[:80]}..." if css else f"[Self-Healing]   - CSS: (none)")
                    if playwright:
                        logger.info(f"[Self-Healing]   - Playwright: {playwright}")
        
        logger.info(f"[Self-Healing] Found {len(alternatives)} alternative selector(s)")
        return alternatives
    
    def _generate_locator_variations(
        self,
        failing_locator: str,
        alternatives: List[Dict[str, Any]],
        suggested_locators: List[str] = None,
        attempt_number: int = 1
    ) -> List[str]:
        """
        Generate multiple locator variations to try progressively.
        
        Strategy (UNIFIED priority across all attempts):
        
        Priority 1: Playwright semantic locators (getByRole, getByLabel, getByText)
        Priority 2: Data attributes (data-automation-id, data-testid) - if semantics fail
        Priority 3: CSS selectors from recorder
        Priority 4: Simplified CSS variations
        
        This ensures we always try the most resilient locators first, falling back
        to specific data attributes only when semantic locators aren't working.
        
        Args:
            failing_locator: The locator that failed
            alternatives: List of alternative selectors from recorder metadata
            suggested_locators: Suggested locators from error message (strict mode)
            attempt_number: Which retry attempt (1=first failure, 2=second, etc.)
        
        Returns: List of locators to try in order
        """
        variations = []
        
        logger.info(f"[Self-Healing] Generating variations for attempt #{attempt_number}")
        logger.info(f"[Self-Healing] Strategy: Playwright semantic → data attributes → CSS")
        
        # 0. Add suggested locators from error message (strict mode violations - ALWAYS first)
        # BUT: Convert getByTestId to CSS selector since framework uses page.locator()
        if suggested_locators:
            logger.info(f"[Self-Healing] Processing {len(suggested_locators)} suggested locators from error")
            for suggestion in suggested_locators:
                # Convert Playwright methods to CSS selectors
                if suggestion.startswith('getByTestId('):
                    # Extract testid: getByTestId('login-button') -> [data-testid="login-button"]
                    testid_match = re.match(r"getByTestId\('([^']+)'\)", suggestion)
                    if testid_match:
                        testid = testid_match.group(1)
                        css_selector = f"[data-testid='{testid}']"
                        variations.insert(0, css_selector)
                        logger.info(f"[Self-Healing] Converted {suggestion} → {css_selector}")
                elif suggestion.startswith('getByRole('):
                    # Convert getByRole('link', { name: 'X' }) → role=link[name='X']
                    role_match = re.match(
                        r"getByRole\(['\"](\w+)['\"](?:,\s*\{\s*name:\s*['\"](.+?)['\"]\s*\})?\)",
                        suggestion
                    )
                    if role_match:
                        sr = role_match.group(1)
                        sn = role_match.group(2) or ''
                        role_sel = f"role={sr}[name='{sn}']" if sn else f"role={sr}"
                        variations.append(role_sel)
                        logger.info(f"[Self-Healing] Converted {suggestion} → {role_sel}")
                    else:
                        logger.info(f"[Self-Healing] Skipping unparseable {suggestion}")
                    continue
                else:
                    variations.append(suggestion)

        # 0b. For strict mode violations from getByText/getByRole, inject solid locator
        # as the very first variation — it uses html+css only so it won't hit the
        # same "resolved to N elements" problem as text-based locators do.
        if failing_locator and not failing_locator.startswith("xpath=") and not failing_locator.startswith("#"):
            step_match_solid = None
            for action in self.recorder_metadata.get("actions", []):
                pw  = (action.get("element") or {}).get("selector", {}).get("playwright") or {}
                vis = (action.get("visibleText") or "").strip()
                by_text_val = re.sub(r"getByText\(['\"](.+?)['\"].*", r"\1", pw.get("byText", ""))
                if vis == failing_locator or by_text_val == failing_locator:
                    step_match_solid = action
                    break
            if step_match_solid:
                try:
                    from app.generators.solid_locator_generator import generate_solid_locator_explained
                    solid_loc, solid_rule = generate_solid_locator_explained(step_match_solid)
                    if solid_loc and solid_rule not in ("raw-css", ""):
                        logger.info(
                            "[Self-Healing] Injecting solid locator (%s) as first variation: %s",
                            solid_rule, solid_loc,
                        )
                        variations.insert(0, solid_loc)
                except Exception as _e:
                    logger.debug("[Self-Healing] solid locator injection failed: %s", _e)

        # 1. Generate simplified CSS variations from failing locator (always useful)
        # Only for CSS-style selectors (not role= or text= engine selectors)
        simplified_css = []
        if '[' in failing_locator and not failing_locator.startswith('role=') and not failing_locator.startswith('text='):
            import re as _re
            # Extract base element
            base_match = _re.match(r'^([a-z]+)', failing_locator.lower())
            if base_match:
                base_element = base_match.group(1)
                
                # Extract all attributes
                attr_pattern = r'\[([^\]]+)\]'
                attrs = _re.findall(attr_pattern, failing_locator)
                
                # Try with each single attribute
                for attr in attrs:
                    simplified_css.append(f"{base_element}[{attr}]")
                
                # Try base element only
                simplified_css.append(base_element)
        
        # 2. Extract HTML data attributes (for attempt 2+)
        html_selectors = []
        for alt in alternatives:
            html = alt.get('html', '')
            if html:
                # Extract data-automation-id (HIGHEST priority - Workday standard)
                auto_id_match = re.search(r'data-automation-id=["\']([^"\']+)["\']', html)
                if auto_id_match:
                    auto_id = auto_id_match.group(1)
                    auto_selector = f"[data-automation-id='{auto_id}']"
                    if auto_selector not in html_selectors:
                        html_selectors.append(auto_selector)
                
                # Extract id attribute
                id_match = re.search(r'\sid=["\']([^"\']+)["\']', html)
                if id_match:
                    element_id = id_match.group(1)
                    if not element_id.startswith('zh'):  # Skip auto-generated IDs like 'zh242'
                        id_selector = f"#{element_id}"
                        if id_selector not in html_selectors:
                            html_selectors.append(id_selector)
                
                # Extract data-testid
                testid_match = re.search(r'data-testid=["\']([^"\']+)["\']', html)
                if testid_match:
                    testid = testid_match.group(1)
                    testid_selector = f"[data-testid='{testid}']"
                    if testid_selector not in html_selectors:
                        html_selectors.append(testid_selector)
                
                # Extract value attribute for input elements (SPA button disambiguation)
                # e.g. <input value="Next"> → input[value='Next'] distinguishes Next/Sign in/Yes
                # that share the same id="#idSIButton9"
                value_match = re.search(r'\svalue=["\']([^"\']+)["\']', html)
                tag_match = re.match(r'^<([a-z]+)', html.lower())
                if value_match and tag_match:
                    el_tag = tag_match.group(1)
                    el_value = value_match.group(1)
                    value_selector = f"{el_tag}[value='{el_value}']"
                    if value_selector not in html_selectors:
                        html_selectors.append(value_selector)
                        logger.info(f"[Self-Healing] Extracted value selector: {value_selector}")
        
        # 3. Extract Playwright methods from recorder
        playwright_selectors = []
        for alt in alternatives:
            playwright = alt.get('playwright', {})
            if playwright and isinstance(playwright, dict):
                # Parse byTestId: "getByTestId('login-button')" → [data-testid='login-button']
                by_testid = playwright.get('byTestId', '')
                if by_testid:
                    testid_match = re.search(r"getByTestId\(['\"]([^'\"]+)['\"]\)", by_testid)
                    if testid_match:
                        css_selector = f"[data-testid='{testid_match.group(1)}']"
                        if css_selector not in playwright_selectors:
                            playwright_selectors.append(css_selector)
                
                # Parse byRole: "getByRole('link', { name: 'Robert Hsing' })" → role=link[name='Robert Hsing']
                by_role = playwright.get('byRole', '')
                if by_role:
                    role_match = re.match(
                        r"getByRole\(['\"](\w+)['\"](?:,\s*\{\s*name:\s*['\"](.+?)['\"]\s*\})?\)",
                        by_role
                    )
                    if role_match:
                        rec_role = role_match.group(1)
                        rec_name = role_match.group(2) or ''
                        if rec_role and rec_name:
                            role_selector = f"role={rec_role}[name='{rec_name}']"
                        else:
                            role_selector = f"role={rec_role}"
                        if role_selector != failing_locator and role_selector not in playwright_selectors:
                            playwright_selectors.append(role_selector)
                
                # Parse byLabel: "getByLabel('My Org Chart')" → [aria-label='My Org Chart']
                by_label = playwright.get('byLabel', '')
                if by_label:
                    label_match = re.search(r"getByLabel\(['\"]([^'\"]+)['\"]\)", by_label)
                    if label_match:
                        label_selector = f"[aria-label='{label_match.group(1)}']"
                        if label_selector not in playwright_selectors:
                            playwright_selectors.append(label_selector)
                
                # Parse byText: "getByText('Robert Hsing')" → text='Robert Hsing'
                by_text = playwright.get('byText', '')
                if by_text:
                    text_match = re.search(r"getByText\(['\"]([^'\"]+)['\"]\)", by_text)
                    if text_match:
                        text_sel = f"text='{text_match.group(1)}'"
                        if text_sel not in playwright_selectors:
                            playwright_selectors.append(text_sel)
        
        # 4. Extract CSS selectors from recorder
        css_selectors = []
        for alt in alternatives:
            css = alt.get('css', '')
            if css and css not in css_selectors:
                css_selectors.append(css)
        
        # 5. UNIFIED PRIORITY: Playwright semantic → data attributes → CSS
        logger.info(f"[Self-Healing] Using unified priority: Playwright semantic → data attributes → CSS")
        
        # Priority 1: Playwright semantic locators (byRole, byLabel, byText)
        # Extract only semantic ones (exclude byTestId which is actually a data attribute)
        semantic_selectors = []
        for sel in playwright_selectors:
            # Skip data-testid selectors (they go in Priority 2)
            if not sel.startswith('[data-testid'):
                semantic_selectors.append(sel)
        
        # Priority 2: Data attributes (data-automation-id, data-testid)
        data_attribute_selectors = []
        # Include data-testid from playwright_selectors
        for sel in playwright_selectors:
            if sel.startswith('[data-testid'):
                data_attribute_selectors.append(sel)
        # Add HTML data attributes
        data_attribute_selectors.extend(html_selectors)
        
        # Assemble in priority order
        variations.extend(semantic_selectors)  # Priority 1: getByRole, getByLabel, getByText
        variations.extend(data_attribute_selectors)  # Priority 2: data-automation-id, data-testid
        variations.extend(css_selectors)  # Priority 3: CSS selectors
        variations.extend(simplified_css)  # Priority 4: Simplified CSS
        
        logger.info(f"[Self-Healing] Generated {len(semantic_selectors)} semantic, "
                   f"{len(data_attribute_selectors)} data-attr, "
                   f"{len(css_selectors)} CSS, "
                   f"{len(simplified_css)} simplified variations")
        
        # 6. Add text-based selectors if visible text available (LOWEST priority - most ambiguous)
        for alt in alternatives:
            visible_text = alt.get('visible_text', '')
            if visible_text and len(visible_text) < 50:
                text_selector = f"text='{visible_text}'"
                if text_selector not in variations:
                    variations.append(text_selector)
        
        # Remove duplicates while preserving order
        seen = set()
        unique_variations = []
        for var in variations:
            if var and var not in seen:
                seen.add(var)
                unique_variations.append(var)
        
        logger.info(f"[Self-Healing] Generated {len(unique_variations)} locator variations:")
        for i, var in enumerate(unique_variations[:10], 1):  # Log first 10
            logger.info(f"[Self-Healing]   {i}. {var[:100]}")
        
        return unique_variations
    
    def _ask_llm_for_best_locator(
        self,
        failing_locator: str,
        alternatives: List[Dict[str, Any]],
        error_msg: str,
        full_logs: str,
    ) -> Optional[str]:
        """Use LLM to select the best alternative locator."""
        
        # Format alternatives for prompt
        alts_text = "\n".join([
            f"Option {i+1}:\n  CSS: {alt.get('css', 'N/A')}\n  XPath: {alt.get('xpath', 'N/A')}\n  Visible Text: {alt.get('visible_text', 'N/A')}\n  Playwright: {alt.get('playwright', {})}"
            for i, alt in enumerate(alternatives)
        ])
        
        prompt = f"""A Playwright test failed because this locator timed out:
FAILING LOCATOR: {failing_locator}

ERROR: {error_msg}

From the recorder metadata, here are alternative selectors that were captured for the same element:
{alts_text}

Your task:
1. Analyze which alternative selector is most reliable for Playwright
2. Prefer Playwright's getByTestId/getByRole/getByLabel/getByText methods over CSS/XPath
3. If playwright methods available, use those (e.g., 'getByTestId("username")')
4. If no playwright methods, prefer CSS selectors over XPath
5. Choose one that's most likely to be stable and visible

Return ONLY the selector string in the correct format for Playwright page.locator():
- For CSS: return the CSS selector as-is (e.g., "#input-t7rh2" or "button[type='submit']")
- For playwright methods: return the method call (e.g., "getByTestId('username')")
- For XPath: return the XPath as-is (e.g., "//input[@id='username']")

Return the best selector string (JUST the string, no explanation or code blocks):"""
        
        try:
            response = self.llm.invoke(prompt)
            response_text = response.content if hasattr(response, 'content') else str(response)
            
            # Extract just the selector (remove any markdown formatting)
            selector = response_text.strip()
            selector = re.sub(r'^```.*?\n|```$', '', selector, flags=re.MULTILINE)
            selector = selector.strip()
            
            logger.info(f"[Self-Healing] LLM suggested locator: {selector}")
            return selector
            
        except Exception as e:
            logger.error(f"[Self-Healing] LLM locator selection failed: {e}")
            return None
    
    def _replace_locator_in_pages(
        self,
        old_locator: str,
        new_locator: str,
        framework_root: Path,
        failed_locator_name: str = None,
    ) -> bool:
        """Replace locator in page object and locator files.
        
        Args:
            old_locator: The failing locator string (e.g., "[data-automation-id='menuItemTitle']")
            new_locator: The replacement locator string
            framework_root: Root directory of the framework
            failed_locator_name: Optional name of the specific locator property (e.g., "homeButton")
                                 If provided, only replaces that specific property
        """
        logger.info(f"[Self-Healing] Looking for locator to replace:")
        logger.info(f"[Self-Healing]   OLD: {old_locator}")
        logger.info(f"[Self-Healing]   NEW: {new_locator}")
        if failed_locator_name:
            logger.info(f"[Self-Healing]   PROPERTY: {failed_locator_name}")

        # --- Sanitise new_locator before writing into a TS string literal ---
        # 1. Strip erroneous text= prefix that wraps an xpath/css locator.
        #    This happens when a previous healing attempt wrote text='Payables'
        #    and then a further attempt re-healed it to text='xpath=...'.
        #    e.g.  text='xpath=//*[@id="..."]'  →  xpath=//*[@id="..."]
        _text_wrap = re.match(r"^text='(.+)'$", new_locator.strip(), re.DOTALL)
        if _text_wrap:
            new_locator = _text_wrap.group(1)
            logger.info(f"[Self-Healing] Stripped text= wrapper from new locator: {new_locator}")

        # 2. Choose the TS string delimiter so the locator content doesn't break it.
        #    xpath=//*[@id="..."] contains double-quotes → wrap in single-quotes.
        #    Anything with single-quotes → wrap in double-quotes.
        #    Both → escape and use double-quotes.
        def _ts_literal(locator: str) -> str:
            """Return a TypeScript string literal that safely contains *locator*."""
            if '"' in locator and "'" not in locator:
                return f"'{locator}'"
            if "'" in locator and '"' not in locator:
                return f'"{locator}"'
            # Both present — escape single-quotes and use single-quote wrapper
            escaped = locator.replace("'", "\\'")
            return f"'{escaped}'"

        success = False

        # Find all page and locator files
        pages_dir = framework_root / "pages"
        locators_dir = framework_root / "locators"
        
        for directory in [pages_dir, locators_dir]:
            if not directory.exists():
                logger.info(f"[Self-Healing] Directory does not exist: {directory}")
                continue
            
            logger.info(f"[Self-Healing] Scanning directory: {directory}")
            file_count = 0
            for file_path in directory.rglob("*.ts"):
                file_count += 1
                try:
                    content = file_path.read_text(encoding='utf-8')
                    
                    # Create variations of old_locator to match escaped versions
                    old_variations = [
                        old_locator,  # Original
                        old_locator.replace("'", "\\'"),  # Escaped single quotes
                        old_locator.replace('"', '\\"'),  # Escaped double quotes
                        old_locator.replace("\\'", "'"),  # Unescape if already escaped
                        old_locator.replace('\\"', '"'),  # Unescape if already escaped
                    ]
                    
                    modified = False
                    
                    # If we have a specific locator property name, use targeted replacement
                    if failed_locator_name:
                        # Match: propertyName: "old_locator" or propertyName = "old_locator"
                        for old_var in old_variations:
                            for quote in ['"', "'", '`']:
                                # Locator file format: propertyName: "locator",
                                pattern = rf'({re.escape(failed_locator_name)}\s*:\s*){quote}{re.escape(old_var)}{quote}'
                                new_lit = _ts_literal(new_locator)
                                replacement = rf'\g<1>{new_lit}'
                                new_content, count = re.subn(pattern, replacement, content)
                                if count > 0:
                                    content = new_content
                                    modified = True
                                    logger.info(f"[Self-Healing] ✓ Targeted replace: {failed_locator_name} = {new_lit}")
                                    break
                            if modified:
                                break
                    
                    # Fallback: broad replacement (only if no specific property or targeted didn't work)
                    if not modified:
                        for old_var in old_variations:
                            new_lit = _ts_literal(new_locator)
                            patterns = [
                                (f'"{old_var}"', new_lit),
                                (f"'{old_var}'", new_lit),
                                (f'`{old_var}`', new_lit),
                            ]
                            
                            for old_pattern, new_pattern in patterns:
                                if old_pattern in content:
                                    # Count replacements to warn about multiple matches
                                    count = content.count(old_pattern)
                                    if count > 1:
                                        logger.warning(f"[Self-Healing] ⚠ Found {count} occurrences of {old_pattern[:50]}... in {file_path.name} - replacing all")
                                    content = content.replace(old_pattern, new_pattern)
                                    modified = True
                                    logger.info(f"[Self-Healing] ✓ Broad replace: {old_pattern[:80]}... → {new_pattern[:80]}...")
                    
                    if modified:
                        file_path.write_text(content, encoding='utf-8')
                        logger.info(f"[Self-Healing] ✓ Updated locator in: {file_path.name}")
                        self.files_fixed_this_run.append(str(file_path.name))
                        success = True
                        
                except Exception as e:
                    logger.error(f"[Self-Healing] Error updating {file_path}: {e}")
            
            logger.info(f"[Self-Healing] Scanned {file_count} TypeScript files in {directory.name}")
        
        if not success:
            logger.warning(f"[Self-Healing] ✗ Locator not found in any page/locator files")
        
        return success
    
    def _llm_fix(
        self,
        content: str,
        error_type: str,
        error_details: Dict[str, Any],
        full_logs: str,
    ) -> str:
        """Use LLM to generate fix for complex errors."""
        prompt = self._build_fix_prompt(content, error_type, error_details, full_logs)
        
        try:
            response = self.llm.invoke(prompt)
            
            # Try to extract code from response (handle CopilotResponse object)
            response_text = response.content if hasattr(response, 'content') else str(response)
            fixed_content = self._extract_fixed_code(response_text, content)
            return fixed_content
            
        except Exception as e:
            logger.error(f"[Self-Healing] LLM fix failed: {e}")
            return content
    
    def _build_fix_prompt(
        self,
        content: str,
        error_type: str,
        error_details: Dict[str, Any],
        full_logs: str,
    ) -> str:
        """Build prompt for LLM to fix the error."""
        error_context = error_details.get("context", "")
        error_msg = error_details.get("match", "")

        # ── Error-type-specific guidance ──────────────────────────────────────
        if error_type == "page_closed":
            specific_instructions = """\
ERROR CAUSE: The browser page/context was closed before a step could run.
This is almost always caused by one of:
  a) A previous click triggered a full-page navigation or opened a new tab/popup,
     invalidating the original `page` reference.
  b) A missing `await page.waitForLoadState()` after a navigation action.

HOW TO FIX (in priority order):
  1. Find the step BEFORE the failing step. If it clicks a navigation link or
     button, add `await page.waitForLoadState('networkidle', { timeout: 30000 });`
     immediately after that click.
  2. If the click opens a NEW TAB, capture it with:
       const [newPage] = await Promise.all([
         page.context().waitForEvent('page'),
         <the triggering click>,
       ]);
       await newPage.waitForLoadState('networkidle');
     Then use `newPage` for all subsequent steps.
  3. For the failing locator itself, add:
       await locator.waitFor({ state: 'visible', timeout: 30000 });
     before calling `.click()`.

STRICT RULES — DO NOT:
  - Add or change Excel/xlsx/data file loading
  - Change the `namedStep(name, page, testinfo, async () => {})` signature
  - Change the `attachScreenshot(name, testinfo, screenshot)` call signature
  - Remove or rename any imports"""
        else:
            specific_instructions = """\
INSTRUCTIONS:
1. Identify the root cause of the error
2. Provide the COMPLETE fixed TypeScript code
3. Ensure all imports have correct paths and extensions
4. Ensure all classes are properly exported with "export default ClassName;"
5. Fix any syntax or type errors
6. Do NOT add Excel/xlsx data loading unless it was already present in the original code
7. Do NOT change the `namedStep` or `attachScreenshot` call signatures"""

        return f"""Fix the following TypeScript Playwright test error.

ERROR TYPE: {error_type}
ERROR MESSAGE: {error_msg}

ERROR CONTEXT FROM LOGS:
```
{error_context}
```

CURRENT CODE:
```typescript
{content}
```

FULL ERROR LOGS (last 2000 chars):
```
{full_logs[-2000:]}
```

{specific_instructions}

Return ONLY the complete fixed TypeScript code inside a single ```typescript ... ``` block, no explanations."""
    
    def _extract_fixed_code(self, llm_response: str, original: str) -> str:
        """Extract fixed code from LLM response."""
        # Try to extract from code blocks
        code_block_pattern = r"```(?:typescript|ts)?\s*([\s\S]*?)\s*```"
        matches = re.findall(code_block_pattern, llm_response)
        
        if matches:
            # Use the largest code block
            return max(matches, key=len).strip()
        
        # If no code blocks, check if response looks like code
        if "import {" in llm_response or "class " in llm_response:
            return llm_response.strip()
        
        # No valid code found
        return original
    
    def _describe_fix(self, original: str, fixed: str) -> str:
        """Generate a human-readable description of what was fixed."""
        if original == fixed:
            return "No changes"
        
        # Count differences
        orig_lines = original.split("\n")
        fixed_lines = fixed.split("\n")
        
        added = len(fixed_lines) - len(orig_lines)
        
        # Check for specific fixes
        fixes = []
        
        if "export default" in fixed and "export default" not in original:
            fixes.append("Added export default statements")
        
        if fixed.count(".ts'") > original.count(".ts'"):
            fixes.append("Added .ts extensions to imports")
        
        if not fixes:
            fixes.append(f"Modified code ({added:+d} lines)")
        
        return ", ".join(fixes)


def execute_trial_with_self_healing(
    script_content: str,
    framework_root: Path,
    headed: bool = True,
    env_overrides: Optional[Dict[str, str]] = None,
    recorder_metadata: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Convenience function to execute trial with self-healing.
    
    Args:
        script_content: The test script content
        framework_root: Path to framework repository root
        headed: Whether to run browser in headed mode
        env_overrides: Environment variable overrides
        recorder_metadata: Optional recorder JSON metadata for locator fixing
    
    Usage:
        result = execute_trial_with_self_healing(code, Path("/repo"), headed=False, recorder_metadata=rec_data)
        if result["success"]:
            print(f"✓ Success after {result['attempts']} attempts")
            print(f"Fixes applied: {result['fixes_applied']}")
        else:
            print(f"✗ Failed after {result['attempts']} attempts")
    """
    executor = SelfHealingTrialExecutor(recorder_metadata=recorder_metadata)
    return executor.execute_with_retry(
        script_content,
        framework_root,
        headed=headed,
        env_overrides=env_overrides,
    )
