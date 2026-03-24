"""Solid locator generator for Oracle Fusion / ADF / Oracle JET recorded flows.

SOURCE POLICY: Only element.html and element.selector.css are used.
  - element.selector.xpath        -> IGNORED
  - element.selector.playwright   -> IGNORED
  - step.visibleText              -> IGNORED

Rule priority (first match wins — mirrors patterns in steps_stage1.json):
  0.  SVG tag with id             -> //*[local-name()='svg'][@id='...']
  1.  IMG with alt attribute      -> //img[@alt='...']
  2.  role=button + aria-label    -> //tag[@role='button' and @aria-label='...']
  3.  role=option + data-afr-label-> //tag[@role='option' and @data-afr-label='...']
  4.  Oracle JET pipe in HTML id  -> //tag[@id='id|pipe']   (NOT CSS descendant)
  5.  title + inner-text compound -> //tag[@title='X' and .//inner[normalize-space(.)='X']]
  6.  HTML id with colon (ADF)    -> xpath=//*[@id="adf:colon:id"]
  7.  HTML clean id               -> #cleanId
  8.  HTML aria-label             -> [aria-label='...']
  9.  HTML data-automation-id     -> [data-automation-id='...']
 10.  CSS simple ADF id           -> xpath=//*[@id="adf:colon:id"] from CSS
 11.  CSS clean                   -> raw CSS  (no colon, no pipe)
 12.  Text from outer HTML tag    -> //tag[normalize-space(.)='text']
"""
from __future__ import annotations

import re
from typing import Optional


# -- HTML helpers --------------------------------------------------------------

def _extract_attr(html: str, attr: str) -> Optional[str]:
    """Return an attribute value from the first opening tag in an HTML string."""
    m = re.search(rf'\b{re.escape(attr)}=["\']([^"\']+)["\']', html or "")
    return m.group(1) if m else None


def _extract_tag(html: str) -> Optional[str]:
    """Return the lowercased tag name from the opening HTML tag."""
    m = re.match(r"<([\w-]+)", (html or "").strip())
    return m.group(1).lower() if m else None


def _extract_id_from_html(html: str) -> Optional[str]:
    """Return the id= attribute value from the FIRST opening tag ONLY.

    Restricts the search to the first tag so that nested child element ids
    (e.g. a <span id="..."> inside a <button>) are NOT mistakenly returned
    as if they belonged to the outer element.

    Examples:
        '<a id="pt1:_UISnvr:0:foo" href="#">'                     ->  'pt1:_UISnvr:0:foo'
        '<input id="idcs-foo|input">'                              ->  'idcs-foo|input'
        '<button><span id="inner|text">Next</span></button>'      ->  None  (no id on button)
        '<div class="x">text</div>'                               ->  None
    """
    # Restrict to the first opening tag only (up to first '>').
    # Attribute values containing '>' are extremely rare in ADF/JET HTML.
    first_gt = (html or "").find('>')
    first_tag = html[:first_gt + 1] if first_gt != -1 else (html or "")
    m = re.search(r'\bid=["\']([^"\']+)["\']', first_tag)
    return m.group(1) if m else None


def _extract_text_from_html(html: str) -> str:
    """Return visible text content of an HTML snippet.

    Removes HTML comments and all tags, then normalises whitespace.
    Handles Oracle JET comment nodes: <!--ko-->Next<!--/ko-->  ->  'Next'
    """
    if not html:
        return ""
    no_comments = re.sub(r'<!--.*?-->', '', html, flags=re.DOTALL)
    no_tags = re.sub(r'<[^>]+>', '', no_comments)
    return ' '.join(no_tags.split()).strip()


def _innermost_tag_for_text(html: str, text: str) -> str:
    """Return the tag of the innermost element that directly contains *text*.

    Falls back to the outermost tag when no direct match is found.

    Examples:
        '<div><span class="x3a0">Payables</span></div>', 'Payables'  ->  'span'
        '<h1 class="xnw ">Create Invoice: </h1>', 'Create Invoice:'  ->  'h1'
    """
    if not html or not text:
        return _extract_tag(html) or "*"
    escaped = re.escape(text.strip())
    m = re.search(r'<([\w-]+)[^>]*>\s*' + escaped + r'\s*</', html, re.IGNORECASE)
    if m:
        return m.group(1).lower()
    return _extract_tag(html) or "*"


def _is_clean_title(value: str) -> bool:
    """Return True when a string is a human-readable semantic label.

    Rejects ADF internal IDs (colons, pipes, double-underscores).

    Examples:
        'Payables'             -> True
        'Settings and Actions' -> True
        'Expand Lines'         -> True
        'pt1:_UISnvr:0:foo'    -> False  (ADF colon id)
        'id|input'             -> False  (pipe)
    """
    if not value or not value.strip():
        return False
    if re.search(r'[:|]', value):
        return False
    if '__' in value:
        return False
    if not re.search(r'[a-zA-Z]', value):
        return False
    return True


# -- CSS helpers ---------------------------------------------------------------

def _has_adf_colon_id(css: str) -> bool:
    """True when css contains an ADF-style colon inside an element ID."""
    m = re.search(r"#([\w:_-]+)", css or "")
    if not m:
        return False
    id_part = m.group(1)
    return ":" in id_part and bool(re.search(r":\d|:_\w|:\w{2,}:\w", id_part))


def _is_simple_css(css: str) -> bool:
    """True when css has no child/descendant combinators (>, space, ~, +)."""
    return ">" not in css and not re.search(r'\s', css.strip())


def _extract_adf_id(css: str) -> Optional[str]:
    """Extract the raw ADF ID value from a CSS string like #pt1:foo:0:bar."""
    m = re.search(r"#([\w:_-]+)", css or "")
    return m.group(1) if m else None


# -- Stability classification --------------------------------------------------

def _locator_stability(locator: str) -> str:
    """Classify robustness as 'high' | 'medium' | 'low'."""
    if "[aria-label=" in locator or "[data-automation-id=" in locator:
        return "high"
    if "[@role=" in locator and ("@aria-label=" in locator or "@data-afr-label=" in locator):
        return "high"
    if "[@title=" in locator and ".//" in locator:
        return "high"
    if "local-name()='svg'" in locator:
        return "high"
    if locator.startswith("xpath=//img[@alt="):
        return "high"
    if locator.startswith("xpath=") or (locator.startswith("#") and " " in locator):
        return "medium"
    if locator.startswith("#") and ":" not in locator:
        return "medium"
    return "low"


# -- Core logic ----------------------------------------------------------------

def _compute(html: str, css: str, action: str) -> tuple[str, str]:
    """Return (locator, rule_name).

    Only html (element.html) and css (element.selector.css) are consulted.
    Rules mirror the XPath patterns found in Oracle Fusion recorded steps.
    """
    outer_tag = _extract_tag(html) or "*"

    # ── Rule 0: SVG element with id ──────────────────────────────────────────
    # SVG elements are namespace-qualified; use local-name() so the xpath works
    # regardless of the xmlns declaration on the element.
    # e.g. <svg id="pt1:_UIShome::icon" aria-label="Home">
    #   -> //*[local-name()='svg'][@id='pt1:_UIShome::icon']
    if outer_tag == "svg":
        html_id = _extract_id_from_html(html)
        if html_id:
            safe_id = html_id.replace("'", "\\'")
            return f"xpath=//*[local-name()='svg'][@id='{safe_id}']", "svg-id"
        aria = _extract_attr(html, "aria-label")
        if aria and _is_clean_title(aria):
            safe = aria.replace("'", "\\'")
            return f"xpath=//*[local-name()='svg'][@aria-label='{safe}']", "svg-aria"

    # ── Rule 1: IMG with alt attribute ───────────────────────────────────────
    # alt is the semantic accessibility label for images — stable across sessions.
    # e.g. <img alt="Tasks">  ->  //img[@alt='Tasks']
    if outer_tag == "img":
        alt = _extract_attr(html, "alt")
        if alt and alt.strip() and _is_clean_title(alt):
            safe = alt.replace("'", "\\'")
            return f"xpath=//img[@alt='{safe}']", "img-alt"

    # ── Rule 2: role=button + aria-label ─────────────────────────────────────
    # ADF uses <a role="button" aria-label="Expand Lines"> for action buttons.
    # Compound predicate is unambiguous and session-independent.
    # e.g.  ->  //a[@role='button' and @aria-label='Expand Lines']
    role = _extract_attr(html, "role")
    aria_label = _extract_attr(html, "aria-label")
    if role == "button" and aria_label and _is_clean_title(aria_label):
        safe_aria = aria_label.replace("'", "\\'")
        return (
            f"xpath=//{outer_tag}[@role='button' and @aria-label='{safe_aria}']",
            "role-aria",
        )

    # ── Rule 3: role=option + data-afr-label ─────────────────────────────────
    # ADF auto-suggest dropdowns use data-afr-label on <li role="option">.
    # This is more stable than the session-indexed id (:su0, :su1, …).
    # e.g.  <li role="option" data-afr-label="FU01 US BU01">
    #   ->  //li[@role='option' and @data-afr-label='FU01 US BU01']
    data_afr_label = _extract_attr(html, "data-afr-label")
    if role == "option" and data_afr_label:
        safe_lbl = data_afr_label.replace("'", "\\'")
        return (
            f"xpath=//{outer_tag}[@role='option' and @data-afr-label='{safe_lbl}']",
            "role-afr-label",
        )

    # ── Rule 4: Oracle JET pipe id ───────────────────────────────────────────
    # Oracle JET encodes  id="componentId|inputSuffix"  in the DOM id attribute.
    # CSS represents this as a descendant combinator (#foo|input → #foo input)
    # which points to the wrong element. For XPath we keep the literal pipe.
    # e.g.  id="idcs-signin-basic-signin-form-username|input"
    #   ->  //input[@id='idcs-signin-basic-signin-form-username|input']
    html_id = _extract_id_from_html(html)
    if html_id and "|" in html_id:
        safe_id = html_id.replace("'", "\\'")
        return f"xpath=//{outer_tag}[@id='{safe_id}']", "jet-pipe-id"

    # ── Rule 5: title + inner-text compound ──────────────────────────────────
    # Oracle Fusion nav items: the container carries title= and a child element
    # repeats the same visible text.  Compound predicate is session-independent
    # and more stable than ADF positional ids (:0:, :1:, …).
    # e.g.  <div title="Payables"><span>Payables</span>…</div>
    #   ->  //div[@title='Payables' and .//span[normalize-space(.)='Payables']]
    if outer_tag not in ("input", "textarea", "select", "img", "svg"):
        title_attr = _extract_attr(html, "title")
        if title_attr and _is_clean_title(title_attr):
            safe_title = title_attr.replace("'", "\\'")
            full_text  = _extract_text_from_html(html)
            if full_text and title_attr.strip() in full_text:
                inner_tag = _innermost_tag_for_text(html, title_attr.strip())
                # Exclude invisible/metadata tags (SVG <title>, <script>, <style>)
                _invisible_tags = {"title", "svg", "script", "style", "defs", "desc"}
                if inner_tag and inner_tag != outer_tag and inner_tag not in _invisible_tags:
                    safe_text = title_attr.strip().replace("'", "\\'")
                    return (
                        f"xpath=//{outer_tag}[@title='{safe_title}' and "
                        f".//{inner_tag}[normalize-space(.)='{safe_text}']]",
                        "title+inner-text",
                    )
            # No matching inner child (or invisible/metadata tag) — use title alone
            return f"xpath=//{outer_tag}[@title='{safe_title}']", "title-only"

    # ── Rule 6: HTML id with colon (ADF session id) ───────────────────────────
    # e.g.  id="_FOpt1:_FOr1:0:_FONSr2:0:RAtl1"
    #   ->  xpath=//*[@id="_FOpt1:_FOr1:0:_FONSr2:0:RAtl1"]
    if html_id and ":" in html_id and "|" not in html_id:
        safe_id = html_id.replace('"', '\\"')
        return f'xpath=//*[@id="{safe_id}"]', "html-id-colon"

    # ── Rule 7: HTML clean id ─────────────────────────────────────────────────
    if html_id and ":" not in html_id and "|" not in html_id:
        return f"#{html_id}", "html-id-clean"

    # ── Rule 8: aria-label ───────────────────────────────────────────────────
    if aria_label and _is_clean_title(aria_label):
        safe = aria_label.replace("'", "\\'")
        return f"[aria-label='{safe}']", "aria-label"

    # ── Rule 9: data-automation-id ───────────────────────────────────────────
    auto_id = _extract_attr(html, "data-automation-id")
    if auto_id:
        safe = auto_id.replace("'", "\\'")
        return f"[data-automation-id='{safe}']", "automation-id"

    # ── Rule 10: CSS simple ADF colon id ─────────────────────────────────────
    if _has_adf_colon_id(css) and _is_simple_css(css):
        adf_id = _extract_adf_id(css)
        if adf_id:
            safe = adf_id.replace('"', '\\"')
            return f'xpath=//*[@id="{safe}"]', "css-id-xpath"

    # ── Rule 11: Clean CSS ────────────────────────────────────────────────────
    if css and ":" not in css and "|" not in css:
        return css, "clean-css"

    # ── Rule 12: Text from outer HTML tag ─────────────────────────────────────
    # Use the OUTER tag (the element being interacted with) and normalize-space(.)
    # so all descendant text is considered.
    # e.g.  <a><span>Save</span></a>  ->  //a[normalize-space(.)='Save']
    # e.g.  <button>Next</button>     ->  //button[normalize-space(.)='Next']
    # Limit to 100 chars to avoid matching entire table contents.
    text = _extract_text_from_html(html)
    if text and len(text) <= 100:
        safe = text.replace("'", "\\'")
        return f"xpath=//{outer_tag}[normalize-space(.)='{safe}']", "text-outer"

    return css or "", "raw-css"


# -- Public API ----------------------------------------------------------------

def generate_solid_locator(step: dict) -> str:
    """Return the most robust Playwright selector string for a recorded step.

    Only element.html and element.selector.css are consulted.
    Playwright metadata, recorded xpath, and visibleText are ignored.
    """
    element = step.get("element") or {}
    html    = element.get("html") or ""
    css     = (element.get("selector") or {}).get("css") or ""
    action  = (step.get("action") or "click").lower()
    loc, _  = _compute(html, css, action)
    return loc


def generate_solid_locator_explained(step: dict) -> tuple[str, str]:
    """Return (locator, rule_name) - for use in check_solid_locators.py."""
    element = step.get("element") or {}
    html    = element.get("html") or ""
    css     = (element.get("selector") or {}).get("css") or ""
    action  = (step.get("action") or "click").lower()
    return _compute(html, css, action)


def generate_solid_locator_option(step: dict) -> dict | None:
    """Return a SelectorOption dict for the Step Review UI, or None if empty.

    Shape:
        { "value": "solidLocator",
          "label": "Solid (auto)",
          "code":  "<locator>",
          "stability": "high" | "medium" | "low" }
    """
    locator = generate_solid_locator(step)
    if not locator:
        return None
    return {
        "value":     "solidLocator",
        "label":     "\u2699 Solid (auto)",
        "code":      locator,
        "stability": _locator_stability(locator),
    }


def generate_solid_locators_for_flow(flow_data: dict) -> dict[int, str]:
    """Return {step_number: locator} for every step in a flow dict."""
    result: dict[int, str] = {}
    for step in flow_data.get("steps") or []:
        n = step.get("step")
        if n is not None:
            result[n] = generate_solid_locator(step)
    return result
