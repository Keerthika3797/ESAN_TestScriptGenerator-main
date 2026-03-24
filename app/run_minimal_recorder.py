"""
Minimal Recorder: preserves metadata.json and also generates richer recorder artifacts.

Outputs inside recordings/<session_name>/
- metadata.json         (existing format preserved)
- steps.json            (new grouped rich-steps format)
- dom_index.json        (new DOM snapshot index)
- failed_xpaths.json    (new placeholder file)
- dom/*.html            (new DOM snapshots)
"""

import argparse
import hashlib
import json
import signal
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page, sync_playwright


MINIMAL_INJECT = r"""
(() => {
    if (window.__minRecInstalled) return;
    window.__minRecInstalled = true;

    const events = [];
    const domSnapshots = [];

    const recorderState = {
        lastEvent: null,
        lastFillTarget: null,
        lastFillValue: null,
        lastDomSignature: null,
        lastDomTempId: null
    };

    const PENDING_EVENTS_KEY = '__minRecPending';
    const PENDING_DOMS_KEY = '__minRecPendingDomSnapshots';

    const safeTrim = (value) => {
        if (value === null || value === undefined) return '';
        return String(value).trim();
    };

    const getSelector = (el) => {
        if (!el || el.nodeType !== 1) return '';
        if (el.id) return `#${el.id}`;
        if (el.name) return `[name="${el.name}"]`;
        const path = [];
        let node = el;
        while (node && node.nodeType === 1) {
            let selector = node.nodeName.toLowerCase();
            if (node.id) {
                selector += `#${node.id}`;
                path.unshift(selector);
                break;
            }
            const className = safeTrim(node.className);
            if (className) {
                selector += '.' + className.split(/\s+/).join('.');
            }
            path.unshift(selector);
            node = node.parentElement;
        }
        return path.join(' > ');
    };

    const getXPath = (el) => {
        if (!el || el.nodeType !== 1) return '';
        if (el.id) return `//*[@id="${el.id}"]`;
        const parts = [];
        let node = el;
        while (node && node.nodeType === 1) {
            let index = 1;
            let sibling = node.previousSibling;
            while (sibling) {
                if (sibling.nodeType === 1 && sibling.tagName === node.tagName) index++;
                sibling = sibling.previousSibling;
            }
            parts.unshift(`${node.tagName.toLowerCase()}[${index}]`);
            node = node.parentElement;
        }
        return '/' + parts.join('/');
    };

    const getRole = (el) => {
        if (!el || !(el instanceof Element)) return '';
        const role = el.getAttribute('role');
        if (role) return role;
        const tag = el.tagName.toLowerCase();
        const type = safeTrim(el.getAttribute('type')).toLowerCase();
        if (tag === 'button' || (tag === 'input' && ['button', 'submit', 'reset'].includes(type))) return 'button';
        if (tag === 'a' && el.getAttribute('href')) return 'link';
        if (tag === 'input' && ['text', 'email', 'password', 'number', 'search', 'tel', 'url'].includes(type)) return 'textbox';
        if (tag === 'input' && type === 'checkbox') return 'checkbox';
        if (tag === 'textarea') return 'textbox';
        if (tag === 'select') return 'combobox';
        return '';
    };

    const getAccessibleName = (el) => {
        if (!el || !(el instanceof Element)) return '';
        const ariaLabel = safeTrim(el.getAttribute('aria-label'));
        if (ariaLabel) return ariaLabel;
        const placeholder = safeTrim(el.getAttribute('placeholder'));
        if (placeholder) return placeholder;
        const title = safeTrim(el.getAttribute('title'));
        if (title) return title;
        const text = safeTrim(el.innerText || el.textContent || '');
        if (text) return text.slice(0, 100);
        return '';
    };

    const buildPlaywrightSelectors = (el) => {
        const selectors = {};
        if (!el || !(el instanceof Element)) return selectors;

        const role = getRole(el);
        const name = getAccessibleName(el);
        if (role && name) {
            selectors.byRole = `getByRole('${role}', { name: '${name.replace(/'/g, "\\'")}' })`;
        }

        const ariaLabel = safeTrim(el.getAttribute('aria-label'));
        if (ariaLabel) {
            selectors.byLabel = `getByLabel('${ariaLabel.replace(/'/g, "\\'")}')`;
        }

        const text = safeTrim(el.innerText || el.textContent || '');
        if (text && text.length < 100) {
            selectors.byText = `getByText('${text.replace(/'/g, "\\'")}')`;
        }

        const placeholder = safeTrim(el.getAttribute('placeholder'));
        if (placeholder) {
            selectors.byPlaceholder = `getByPlaceholder('${placeholder.replace(/'/g, "\\'")}')`;
        }

        const testId = el.getAttribute('data-testid') || el.getAttribute('data-test-id');
        if (testId) {
            selectors.byTestId = `getByTestId('${testId}')`;
        }

        return selectors;
    };

    const getMeaningfulElement = (el) => {
        if (!el || !(el instanceof Element)) return el;
        const interactiveSelector = [
            'button',
            'a',
            'input',
            'textarea',
            'select',
            '[role="button"]',
            '[role="link"]',
            '[role="menuitem"]',
            '[role="option"]',
            '[aria-label]',
            '[title]',
            '[onclick]'
        ].join(',');
        return el.closest(interactiveSelector) || el;
    };

    const getLabel = (el) => {
        if (!el || !(el instanceof Element)) return null;

        if (
            el instanceof HTMLInputElement ||
            el instanceof HTMLTextAreaElement ||
            el instanceof HTMLSelectElement
        ) {
            if (el.labels && el.labels.length > 0) {
                const labelText = safeTrim(el.labels[0]?.textContent);
                if (labelText) return labelText;
            }
        }

        const ariaLabel = safeTrim(el.getAttribute('aria-label'));
        if (ariaLabel) return ariaLabel;

        const ariaLabelledBy = safeTrim(el.getAttribute('aria-labelledby'));
        if (ariaLabelledBy) {
            for (const id of ariaLabelledBy.split(/\s+/)) {
                const ref = document.getElementById(id);
                const text = safeTrim(ref?.textContent);
                if (text) return text;
            }
        }

        const parentLabelText = safeTrim(el.closest('label')?.textContent);
        if (parentLabelText) return parentLabelText;

        return null;
    };

    const getDropdownOptions = (el) => {
        if (!(el instanceof HTMLSelectElement)) return [];
        return Array.from(el.options).map(option => safeTrim(option.text)).filter(Boolean);
    };

    const getValue = (el) => {
        if (
            el instanceof HTMLInputElement ||
            el instanceof HTMLTextAreaElement ||
            el instanceof HTMLSelectElement
        ) {
            if (el instanceof HTMLInputElement && el.type === 'password') {
                return '***';
            }
            return el.value;
        }
        return null;
    };

    const getSelectedValue = (el) => {
        if (el instanceof HTMLSelectElement) return el.value;
        return null;
    };

    const getText = (el) => {
        if (!el || !(el instanceof Element)) return null;
        const text = safeTrim(el.textContent);
        return text || null;
    };

    const loadArray = (key) => {
        try {
            const raw = localStorage.getItem(key);
            const parsed = raw ? JSON.parse(raw) : [];
            return Array.isArray(parsed) ? parsed : [];
        } catch {
            return [];
        }
    };

    const saveArray = (key, value) => {
        try {
            localStorage.setItem(key, JSON.stringify(value));
        } catch {}
    };

    const flushToLocalStorage = () => {
        try {
            if (events.length > 0) {
                const pendingEvents = loadArray(PENDING_EVENTS_KEY);
                pendingEvents.push(...events);
                saveArray(PENDING_EVENTS_KEY, pendingEvents);
                events.length = 0;
            }
            if (domSnapshots.length > 0) {
                const pendingDoms = loadArray(PENDING_DOMS_KEY);
                pendingDoms.push(...domSnapshots);
                saveArray(PENDING_DOMS_KEY, pendingDoms);
                domSnapshots.length = 0;
            }
        } catch {}
    };

    const restorePending = () => {
        try {
            const pendingEvents = loadArray(PENDING_EVENTS_KEY);
            if (pendingEvents.length > 0) {
                events.push(...pendingEvents);
                localStorage.removeItem(PENDING_EVENTS_KEY);
            }
            const pendingDoms = loadArray(PENDING_DOMS_KEY);
            if (pendingDoms.length > 0) {
                domSnapshots.push(...pendingDoms);
                localStorage.removeItem(PENDING_DOMS_KEY);
            }
        } catch {}
    };

    const ensureDomSnapshot = () => {
        const html = document.documentElement ? document.documentElement.outerHTML : '';
        const pageUrl = window.location.href;
        const pageTitle = document.title || null;
        const signature = `${pageUrl}::${html}`;

        if (recorderState.lastDomSignature === signature && recorderState.lastDomTempId) {
            return recorderState.lastDomTempId;
        }

        const tempId = `dom_tmp_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
        domSnapshots.push({
            tempId,
            html,
            pageUrl,
            pageTitle,
            timestamp: new Date().toISOString()
        });
        recorderState.lastDomSignature = signature;
        recorderState.lastDomTempId = tempId;
        return tempId;
    };

    const emit = (operation, rawEl, extra = {}) => {
        const el = getMeaningfulElement(rawEl);
        const text = getText(el);
        const domTempId = ensureDomSnapshot();
        const payload = {
            operation,
            tagName: el?.tagName ?? null,
            label: getLabel(el),
            text,
            value: getValue(el),
            selectedValue: getSelectedValue(el),
            dropdownOptions: getDropdownOptions(el),
            outerHTML: el?.outerHTML ?? null,
            pageUrl: window.location.href,
            pageTitle: document.title || null,
            timestamp: new Date().toISOString(),
            key: extra.key ?? null,
            __domTempId: domTempId,
            legacyAction:
                operation === 'fill' ? 'input' :
                operation === 'select' ? 'change' :
                operation,
            visibleText: getAccessibleName(el) || text || '',
            element: {
                html: el?.outerHTML ?? null,
                selector: {
                    css: getSelector(el),
                    xpath: getXPath(el),
                    playwright: buildPlaywrightSelectors(el)
                }
            }
        };

        const eventKey = JSON.stringify({
            operation: payload.operation,
            tagName: payload.tagName,
            label: payload.label,
            text: payload.text,
            value: payload.value,
            selectedValue: payload.selectedValue,
            outerHTML: payload.outerHTML,
            pageUrl: payload.pageUrl,
            pageTitle: payload.pageTitle,
            key: payload.key ?? null
        });

        if (recorderState.lastEvent === eventKey) {
            return;
        }

        if (
            operation === 'change' &&
            recorderState.lastFillTarget === payload.outerHTML &&
            recorderState.lastFillValue === payload.value
        ) {
            return;
        }

        if (operation === 'fill') {
            recorderState.lastFillTarget = payload.outerHTML;
            recorderState.lastFillValue = payload.value;
        }

        recorderState.lastEvent = eventKey;
        events.push(payload);
    };

    restorePending();

    let lastMousedownTime = 0;
    document.addEventListener('mousedown', (event) => {
        const now = Date.now();
        if (now - lastMousedownTime <= 100) return;

        let clickable = event.target;
        for (let i = 0; i < 5 && clickable; i++) {
            const tag = clickable.tagName;
            const type = safeTrim(clickable.type).toLowerCase();
            const role = clickable.getAttribute && clickable.getAttribute('role');
            const onclick = clickable.onclick || (clickable.hasAttribute && clickable.hasAttribute('onclick'));
            if (
                tag === 'BUTTON' ||
                tag === 'A' ||
                (tag === 'INPUT' && ['submit', 'button', 'reset'].includes(type)) ||
                role === 'button' ||
                onclick
            ) {
                emit('click', clickable);
                lastMousedownTime = now;
                flushToLocalStorage();
                restorePending();
                break;
            }
            clickable = clickable.parentElement;
        }
    }, { capture: true, passive: true });

    document.addEventListener('click', (event) => {
        const now = Date.now();
        if (now - lastMousedownTime > 100) {
            emit('click', event.target);
        }
    }, { capture: true, passive: true });

    document.addEventListener('input', (event) => {
        emit('fill', event.target);
    }, { capture: true, passive: true });

    document.addEventListener('change', (event) => {
        const target = event.target;
        if (target instanceof HTMLSelectElement) {
            emit('select', target);
        } else {
            emit('change', target);
        }
    }, { capture: true, passive: true });

    document.addEventListener('keydown', (event) => {
        const allowedKeys = ['Tab', 'Enter'];
        if (!allowedKeys.includes(event.key)) return;
        emit('keydown', event.target, { key: event.key });
    }, { capture: true, passive: true });

    document.addEventListener('submit', (event) => {
        const submitTarget = event.target.querySelector('[type="submit"], button[type="submit"], button:not([type])') || event.target;
        emit('click', submitTarget);
    }, { capture: true, passive: true });

    window.addEventListener('beforeunload', flushToLocalStorage, { capture: true });
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
            flushToLocalStorage();
        }
    }, { capture: true });

    window.__getRecordedActions = () => {
        restorePending();
        const result = events.slice();
        events.length = 0;
        return result;
    };

    window.__getRecordedDomSnapshots = () => {
        restorePending();
        const result = domSnapshots.slice();
        domSnapshots.length = 0;
        return result;
    };

    window.__flushActions = () => {
        flushToLocalStorage();
        restorePending();
        const actionResult = events.slice();
        const domResult = domSnapshots.slice();
        events.length = 0;
        domSnapshots.length = 0;
        return { actions: actionResult, domSnapshots: domResult };
    };
})();
"""


def normalize_dom(html: str) -> str:
    return (
        (html or "")
        .replace('data-reactroot=""', '')
        .replace('\r\n', '\n')
        .replace('\r', '\n')
        .strip()
    )


def hash_html(html: str) -> str:
    return hashlib.sha256(normalize_dom(html).encode("utf-8")).hexdigest()


def ensure_json_file(path: Path, default_value) -> None:
    if not path.exists():
        path.write_text(json.dumps(default_value, indent=2), encoding="utf-8")


def load_json_file(path: Path, default_value):
    if not path.exists():
        return default_value
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default_value


def load_dom_index(dom_index_path: Path) -> list[dict]:
    data = load_json_file(dom_index_path, [])
    return data if isinstance(data, list) else []


def write_dom_index(dom_index_path: Path, dom_index: list[dict]) -> None:
    dom_index_path.write_text(json.dumps(dom_index, indent=2), encoding="utf-8")


def persist_dom_snapshot(
    session_dir: Path,
    dom_dir: Path,
    dom_index_path: Path,
    dom_index: list[dict],
    temp_dom_map: dict[str, dict],
    snapshot: dict,
) -> dict | None:
    html = snapshot.get("html") or ""
    if not html:
        return None

    page_url = snapshot.get("pageUrl") or ""
    page_title = snapshot.get("pageTitle")
    dom_hash = hash_html(html)

    existing = next(
        (entry for entry in dom_index if entry.get("hash") == dom_hash and entry.get("pageUrl") == page_url),
        None,
    )

    if existing is None:
        dom_id = f"dom_{str(len(dom_index) + 1).zfill(4)}"
        file_name = f"{dom_id}.html"
        relative_file = f"dom/{file_name}"
        (session_dir / relative_file).write_text(html, encoding="utf-8")

        existing = {
            "domId": dom_id,
            "hash": dom_hash,
            "pageUrl": page_url,
            "pageTitle": page_title,
            "timestamp": snapshot.get("timestamp") or datetime.now().isoformat(),
            "file": relative_file,
        }
        dom_index.append(existing)
        write_dom_index(dom_index_path, dom_index)

    result = {
        "domId": existing.get("domId"),
        "domHash": existing.get("hash"),
        "domFile": existing.get("file"),
        "pageTitle": page_title or existing.get("pageTitle"),
    }

    temp_id = snapshot.get("tempId")
    if temp_id:
        temp_dom_map[temp_id] = result

    return result


def get_best_target_name(step: dict) -> str:
    for key in ("label", "text", "selectedValue"):
        value = step.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    if (
        step.get("operation") == "fill"
        and step.get("tagName") == "INPUT"
        and not step.get("label")
        and isinstance(step.get("value"), str)
        and len(step.get("value")) == 1
    ):
        return "OTP Digit"

    return step.get("tagName") or "Element"


def build_detail(step: dict, step_number: int, otp_counter_ref: dict) -> str:
    operation = str(step.get("operation") or "action").capitalize()
    target = get_best_target_name(step)
    if step.get("operation") == "fill" and target == "OTP Digit":
        otp_counter_ref["count"] += 1
        return f"Step {step_number} Fill OTP Digit {otp_counter_ref['count']}"
    return f"Step {step_number} {operation} {target}"


def group_steps_by_page_url(steps: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    otp_counter_ref = {"count": 0}

    for index, step in enumerate(steps, start=1):
        page_url = step.get("pageUrl") or "UNKNOWN_PAGE"
        json_step = {
            "detail": build_detail(step, index, otp_counter_ref),
            "operation": step.get("operation"),
            "tagName": step.get("tagName"),
            "label": step.get("label"),
            "text": step.get("text"),
            "value": step.get("value"),
            "selectedValue": step.get("selectedValue"),
            "dropdownOptions": step.get("dropdownOptions") or [],
            "outerHTML": step.get("outerHTML"),
            "pageUrl": page_url,
            "pageTitle": step.get("pageTitle"),
            "domId": step.get("domId"),
            "domHash": step.get("domHash"),
            "domFile": step.get("domFile"),
            "timestamp": step.get("timestamp"),
        }
        if step.get("key"):
            json_step["key"] = step.get("key")

        grouped.setdefault(page_url, []).append(json_step)

    return grouped


def write_steps_json(steps_path: Path, rich_steps: list[dict]) -> None:
    grouped = group_steps_by_page_url(rich_steps)
    steps_path.write_text(json.dumps(grouped, indent=2), encoding="utf-8")


def _event_timestamp_to_epoch_ms(event_timestamp) -> int:
    if isinstance(event_timestamp, (int, float)):
        return int(event_timestamp)
    if isinstance(event_timestamp, str) and event_timestamp.strip():
        try:
            return int(datetime.fromisoformat(event_timestamp.replace("Z", "+00:00")).timestamp() * 1000)
        except Exception:
            pass
    return int(time.time() * 1000)


def rich_event_to_metadata_action(event: dict, page_id: str) -> dict:
    return {
        "action": event.get("legacyAction") or event.get("operation") or "unknown",
        "timestamp": _event_timestamp_to_epoch_ms(event.get("timestamp")),
        "pageUrl": event.get("pageUrl") or "",
        "pageTitle": event.get("pageTitle") or "",
        "visibleText": event.get("visibleText") or event.get("text") or event.get("label") or "",
        "pageId": page_id,
        "element": {
            "html": (event.get("element") or {}).get("html") or event.get("outerHTML"),
            "selector": ((event.get("element") or {}).get("selector") or {}),
        },
    }


def main():
    parser = argparse.ArgumentParser(
        description="Minimal Recorder: preserves metadata.json and also emits steps/dom artifacts"
    )
    parser.add_argument("--url", required=True, help="Starting URL")
    parser.add_argument("--output-dir", default="recordings", help="Output directory")
    parser.add_argument("--session-name", default=None, help="Session name (default: timestamp)")
    parser.add_argument("--browser", default="chromium", choices=["chromium", "firefox", "webkit"])
    parser.add_argument("--headless", action="store_true", help="Run in headless mode")
    parser.add_argument("--timeout", type=int, default=None, help="Auto-stop after N seconds")

    args = parser.parse_args()

    url = args.url
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
        print(f"[URL Normalized] {args.url} -> {url}")

    output_root = Path(args.output_dir).resolve()
    output_root.mkdir(parents=True, exist_ok=True)

    session_name = args.session_name or datetime.now().strftime("%Y%m%d_%H%M%S")
    session_dir = output_root / session_name
    session_dir.mkdir(parents=True, exist_ok=True)

    output_path = session_dir / "metadata.json"
    dom_dir = session_dir / "dom"
    dom_dir.mkdir(parents=True, exist_ok=True)
    dom_index_path = session_dir / "dom_index.json"
    steps_path = session_dir / "steps.json"
    failed_xpaths_path = session_dir / "failed_xpaths.json"

    ensure_json_file(dom_index_path, [])
    ensure_json_file(failed_xpaths_path, [])
    ensure_json_file(steps_path, {})

    recording = {
        "metadataVersion": "2025.minimal",
        "flowId": session_name,
        "startTime": datetime.now().isoformat(),
        "startUrl": url,
        "browser": args.browser,
        "actions": [],
        "pages": {},
    }

    rich_steps: list[dict] = []
    dom_index = load_dom_index(dom_index_path)
    temp_dom_map: dict[str, dict] = {}

    print(f"[Minimal Recorder] Session: {session_name}")
    print(f"[Minimal Recorder] URL: {url}")
    print(f"[Minimal Recorder] Output: {output_path}")
    print(f"[Minimal Recorder] Rich Steps: {steps_path}")
    print(f"[Minimal Recorder] Press Ctrl+C to stop\n")

    pw = sync_playwright().start()
    browser = getattr(pw, args.browser).launch(headless=args.headless)
    context = browser.new_context()

    event_queue = deque()
    queue_lock = threading.Lock()
    stop_event = threading.Event()
    write_lock = threading.Lock()

    def background_writer():
        last_action_write = 0
        last_step_write = 0
        while not stop_event.is_set():
            time.sleep(1)
            with write_lock:
                if len(recording["actions"]) > last_action_write:
                    try:
                        output_path.write_text(json.dumps(recording, indent=2), encoding="utf-8")
                        last_action_write = len(recording["actions"])
                    except Exception as exc:
                        print(f"[Error] Background metadata write failed: {exc}")
                if len(rich_steps) > last_step_write:
                    try:
                        write_steps_json(steps_path, rich_steps)
                        last_step_write = len(rich_steps)
                    except Exception as exc:
                        print(f"[Error] Background steps write failed: {exc}")

    writer_thread = threading.Thread(target=background_writer, daemon=True)
    writer_thread.start()

    active_pages: dict[int, dict] = {}
    page_counter = [0]

    def get_page_id(page: Page) -> str:
        page_key = id(page)
        if page_key not in active_pages:
            page_counter[0] += 1
            page_id = f"page-{page_counter[0]}"
            active_pages[page_key] = {
                "pageId": page_id,
                "url": page.url,
                "title": "",
                "openedAt": datetime.now().isoformat(),
            }
            recording["pages"][page_id] = active_pages[page_key]
            print(f"[NEW TAB] {page_id}: {page.url}")
        return active_pages[page_key]["pageId"]

    def flush_page_payload(page: Page):
        try:
            if page.is_closed():
                return {"actions": [], "domSnapshots": []}
            payload = page.evaluate(
                """() => ({
                    actions: window.__getRecordedActions ? window.__getRecordedActions() : [],
                    domSnapshots: window.__getRecordedDomSnapshots ? window.__getRecordedDomSnapshots() : []
                })"""
            )
            if not isinstance(payload, dict):
                return {"actions": [], "domSnapshots": []}
            return {
                "actions": payload.get("actions") or [],
                "domSnapshots": payload.get("domSnapshots") or [],
            }
        except Exception:
            return {"actions": [], "domSnapshots": []}

    def poll_page_actions(page: Page) -> int:
        payload = flush_page_payload(page)
        actions = payload.get("actions") or []
        dom_snapshots = payload.get("domSnapshots") or []
        if not actions and not dom_snapshots:
            return 0

        page_id = get_page_id(page)

        with write_lock:
            for snapshot in dom_snapshots:
                persist_dom_snapshot(session_dir, dom_dir, dom_index_path, dom_index, temp_dom_map, snapshot)

        with queue_lock:
            for event in actions:
                event["pageId"] = page_id
                event_queue.append(event)

        return len(actions)

    def setup_page(page: Page):
        try:
            def on_load():
                try:
                    page_id = get_page_id(page)
                    active_pages[id(page)]["url"] = page.url
                    active_pages[id(page)]["title"] = page.title()
                    recording["pages"][page_id] = active_pages[id(page)]
                    print(f"[LOADED] {page_id}: {page.url}")
                    try:
                        page.evaluate(MINIMAL_INJECT)
                    except Exception:
                        pass
                except Exception as exc:
                    print(f"[Error] on_load: {exc}")

            page.on("load", on_load)
            page.on("framenavigated", lambda frame: poll_page_actions(page) if frame == page.main_frame else None)
        except Exception as exc:
            print(f"[Error] setup_page: {exc}")

    def on_page(page: Page):
        page_id = get_page_id(page)
        print(f"[NEW TAB] {page_id} - URL: {page.url}")
        setup_page(page)

        def inject_async():
            try:
                page.wait_for_load_state("domcontentloaded", timeout=5000)
                print(f"[TAB LOADED] {page_id}: {page.url}")
                for attempt in range(3):
                    try:
                        page.evaluate(MINIMAL_INJECT)
                        print(f"[TAB READY] {page_id}")
                        poll_page_actions(page)
                        break
                    except Exception:
                        if attempt < 2:
                            time.sleep(0.2)
                        else:
                            print(f"[TAB WARNING] {page_id}: Script injection failed after 3 attempts")
            except Exception as exc:
                print(f"[TAB ERROR] {page_id}: {exc}")
                try:
                    page.evaluate(MINIMAL_INJECT)
                    print(f"[TAB READY] {page_id} (fallback)")
                    poll_page_actions(page)
                except Exception:
                    print(f"[TAB FAILED] {page_id}: Could not inject recorder script")

        threading.Thread(target=inject_async, daemon=True).start()

    context.on("page", on_page)

    page = context.new_page()
    setup_page(page)

    try:
        print(f"[LOADING] {url}...")
        page.goto(url, wait_until="domcontentloaded", timeout=15000)
        print(f"[LOADED] {page.url}")
        try:
            page.evaluate(MINIMAL_INJECT)
            print(f"[READY] Recorder active on {page.url}\n")
        except Exception as inject_err:
            print(f"[WARNING] Script injection failed: {inject_err}")
            print("[INFO] Will retry injection on interaction...\n")
    except Exception as exc:
        print(f"[ERROR] Navigation failed: {exc}")
        print("[INFO] Recorder will try to work with current page state...\n")

    def signal_handler(sig, frame):
        stop_event.set()

    signal.signal(signal.SIGINT, signal_handler)
    try:
        signal.signal(signal.SIGTERM, signal_handler)
    except (AttributeError, ValueError):
        pass

    start_time = time.time()
    last_poll_time = 0.0

    try:
        while not stop_event.is_set():
            current_time = time.time()
            if (current_time - last_poll_time) >= 0.05:
                last_poll_time = current_time
                for page_key in list(active_pages.keys()):
                    try:
                        for open_page in context.pages:
                            if id(open_page) == page_key and not open_page.is_closed():
                                poll_page_actions(open_page)
                                break
                    except Exception:
                        pass

            while True:
                with queue_lock:
                    if not event_queue:
                        break
                    event = event_queue.popleft()

                page_id = event.get("pageId", "")
                dom_info = temp_dom_map.get(event.get("__domTempId"), {})
                rich_step = {
                    "operation": event.get("operation"),
                    "tagName": event.get("tagName"),
                    "label": event.get("label"),
                    "text": event.get("text"),
                    "value": event.get("value"),
                    "selectedValue": event.get("selectedValue"),
                    "dropdownOptions": event.get("dropdownOptions") or [],
                    "outerHTML": event.get("outerHTML"),
                    "pageUrl": event.get("pageUrl"),
                    "pageTitle": dom_info.get("pageTitle") or event.get("pageTitle"),
                    "domId": dom_info.get("domId"),
                    "domHash": dom_info.get("domHash"),
                    "domFile": dom_info.get("domFile"),
                    "timestamp": event.get("timestamp") or datetime.now().isoformat(),
                }
                if event.get("key"):
                    rich_step["key"] = event.get("key")

                metadata_action = rich_event_to_metadata_action(event, page_id)

                with write_lock:
                    rich_steps.append(rich_step)
                    recording["actions"].append(metadata_action)

                operation = str(event.get("operation") or "").upper()
                page_url = event.get("pageUrl") or ""
                print(f"[{operation}] [{page_id}] {page_url}")

            if args.timeout and (time.time() - start_time) >= args.timeout:
                print(f"\n[Minimal Recorder] Timeout reached ({args.timeout}s)")
                stop_event.set()
                break

            time.sleep(0.05)

    except KeyboardInterrupt:
        print("\n[Minimal Recorder] Stopping...")
        stop_event.set()

    print("[Minimal Recorder] Final action collection...")
    time.sleep(0.3)

    for page_key in list(active_pages.keys()):
        try:
            for open_page in list(context.pages):
                if id(open_page) == page_key and not open_page.is_closed():
                    try:
                        open_page.evaluate(
                            """() => {
                                if (window.__flushActions) {
                                    return window.__flushActions();
                                }
                                return { actions: [], domSnapshots: [] };
                            }"""
                        )
                    except Exception:
                        pass
                    poll_page_actions(open_page)
                    break
        except Exception:
            pass

    time.sleep(0.2)
    while True:
        with queue_lock:
            if not event_queue:
                break
            event = event_queue.popleft()

        page_id = event.get("pageId", "")
        dom_info = temp_dom_map.get(event.get("__domTempId"), {})
        rich_step = {
            "operation": event.get("operation"),
            "tagName": event.get("tagName"),
            "label": event.get("label"),
            "text": event.get("text"),
            "value": event.get("value"),
            "selectedValue": event.get("selectedValue"),
            "dropdownOptions": event.get("dropdownOptions") or [],
            "outerHTML": event.get("outerHTML"),
            "pageUrl": event.get("pageUrl"),
            "pageTitle": dom_info.get("pageTitle") or event.get("pageTitle"),
            "domId": dom_info.get("domId"),
            "domHash": dom_info.get("domHash"),
            "domFile": dom_info.get("domFile"),
            "timestamp": event.get("timestamp") or datetime.now().isoformat(),
        }
        if event.get("key"):
            rich_step["key"] = event.get("key")

        metadata_action = rich_event_to_metadata_action(event, page_id)

        with write_lock:
            rich_steps.append(rich_step)
            recording["actions"].append(metadata_action)

    recording["endTime"] = datetime.now().isoformat()
    recording["totalActions"] = len(recording["actions"])
    recording["totalPages"] = len(recording["pages"])

    with write_lock:
        output_path.write_text(json.dumps(recording, indent=2), encoding="utf-8")
        write_steps_json(steps_path, rich_steps)
        write_dom_index(dom_index_path, dom_index)
        ensure_json_file(failed_xpaths_path, [])

    print("\n[Minimal Recorder] Cleaning up...")
    try:
        for open_page in context.pages:
            try:
                open_page.close()
            except Exception:
                pass
        try:
            context.close()
        except Exception:
            pass
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass
        print("[Minimal Recorder] Cleanup complete")
    except Exception as exc:
        print(f"[Warning] Cleanup error (can be ignored): {exc}")

    print(f"\n[Minimal Recorder] Session saved to: {output_path}")
    print(f"[Minimal Recorder] Rich steps saved to: {steps_path}")
    print(f"[Minimal Recorder] DOM index saved to: {dom_index_path}")
    print(f"[Minimal Recorder] Failed XPaths saved to: {failed_xpaths_path}")
    print(f"[Minimal Recorder] Total actions: {recording['totalActions']}")
    print(f"[Minimal Recorder] Total pages: {recording['totalPages']}")

    print("\n[Minimal Recorder] Stopped")
    print(f"[Minimal Recorder] Captured {len(recording['actions'])} actions across {len(recording['pages'])} pages")
    print(f"[Minimal Recorder] Saved to: {output_path}")


if __name__ == "__main__":
    main()
