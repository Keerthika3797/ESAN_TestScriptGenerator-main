import json
import re
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class OuterHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root_tag: Optional[str] = None
        self.root_attrs: Dict[str, str] = {}
        self.all_tags: List[str] = []
        self.text_chunks: List[str] = []
        self._captured_root = False

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self.all_tags.append(tag)
        if not self._captured_root:
            self.root_tag = tag
            self.root_attrs = {k: (v if v is not None else "") for k, v in attrs}
            self._captured_root = True

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self.all_tags.append(tag)
        if not self._captured_root:
            self.root_tag = tag
            self.root_attrs = {k: (v if v is not None else "") for k, v in attrs}
            self._captured_root = True

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if text:
            self.text_chunks.append(text)

    def handle_entityref(self, name: str) -> None:
        self.text_chunks.append(unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        self.text_chunks.append(unescape(f"&#{name};"))


def normalize_space(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = re.sub(r"\s+", " ", value).strip()
    return value or None


def split_class_tokens(class_value: str) -> List[str]:
    if not class_value:
        return []
    return [token for token in re.split(r"\s+", class_value.strip()) if token]


def parse_style(style_value: str) -> Dict[str, str]:
    style_map: Dict[str, str] = {}
    if not style_value:
        return style_map

    for item in style_value.split(";"):
        item = item.strip()
        if not item or ":" not in item:
            continue
        key, value = item.split(":", 1)
        key = key.strip()
        value = value.strip()
        if key:
            style_map[key] = value

    return style_map


def detect_framework_hints(tag: Optional[str], attrs: Dict[str, str], class_tokens: List[str]) -> List[str]:
    hints = set()
    joined_classes = " ".join(class_tokens).lower()
    joined_attr_names = " ".join(attrs.keys()).lower()

    if any(key.startswith("data-afr-") for key in attrs) or "_afr" in joined_attr_names:
        hints.add("oracle-adf")

    if "data-oj-internal" in attrs or "oj-" in joined_classes:
        hints.add("oracle-jet")

    if any(key.startswith("aria-") for key in attrs):
        hints.add("aria-rich")

    if tag == "svg":
        hints.add("svg")

    return sorted(hints)


def infer_metadata(tag: Optional[str], attrs: Dict[str, str], descendant_text: Optional[str]) -> Dict[str, Any]:
    tag = (tag or "").lower()
    role = attrs.get("role")
    input_type = attrs.get("type")

    clickable_tags = {"button", "a", "summary", "option", "label"}
    editable_tags = {"input", "textarea", "select"}

    is_clickable = (
        tag in clickable_tags
        or role in {"button", "link", "tab", "option", "menuitem", "checkbox", "radio"}
        or "onclick" in attrs
        or tag in {"img", "svg"}
    )

    is_editable = tag in editable_tags or role in {"textbox", "combobox", "searchbox", "spinbutton"}

    return {
        "role": role,
        "inputType": input_type,
        "isClickable": is_clickable,
        "isEditable": is_editable,
        "hasId": "id" in attrs,
        "hasName": "name" in attrs,
        "hasClass": "class" in attrs,
        "hasText": bool(descendant_text),
        "hasTitle": "title" in attrs,
        "hasAlt": "alt" in attrs,
        "hasAriaLabel": "aria-label" in attrs,
        "hasPlaceholder": "placeholder" in attrs,
        "hasDataAttrs": any(key.startswith("data-") for key in attrs),
    }


def parse_outer_html(outer_html: str) -> Dict[str, Any]:
    parser = OuterHTMLParser()
    parser.feed(outer_html)
    parser.close()

    attrs = dict(parser.root_attrs or {})
    tag = (parser.root_tag or "").lower() or None
    descendant_text = normalize_space(" ".join(parser.text_chunks)) if parser.text_chunks else None
    class_tokens = split_class_tokens(attrs.get("class", ""))
    dataset = {k[5:]: v for k, v in attrs.items() if k.startswith("data-")}
    aria = {k: v for k, v in attrs.items() if k.startswith("aria-")}
    style_map = parse_style(attrs.get("style", ""))
    child_tags = [t.lower() for t in parser.all_tags[1:]] if len(parser.all_tags) > 1 else []

    return {
        "rootTagFromHtml": tag,
        "attributes": attrs,
        "dataset": dataset,
        "aria": aria,
        "classTokens": class_tokens,
        "styleMap": style_map,
        "childTags": child_tags,
        "descendantText": descendant_text,
        "frameworkHints": detect_framework_hints(tag, attrs, class_tokens),
        "inferred": infer_metadata(tag, attrs, descendant_text),
    }


def enrich_step(step: Dict[str, Any]) -> Dict[str, Any]:
    """
    Enrich a single step in-place structure without merging/rearranging steps.
    """
    enriched = dict(step)
    outer_html = enriched.get("outerHTML")

    if not outer_html or not isinstance(outer_html, str):
        enriched["outerHtmlParsed"] = False
        return enriched

    try:
        parsed = parse_outer_html(outer_html)
    except Exception as exc:
        enriched["outerHtmlParsed"] = False
        enriched["outerHtmlParseError"] = str(exc)
        return enriched

    enriched["outerHtmlParsed"] = True
    enriched["rootTagFromHtml"] = parsed["rootTagFromHtml"]

    # Full extracted structures
    enriched["attributes"] = parsed["attributes"]
    enriched["dataset"] = parsed["dataset"]
    enriched["aria"] = parsed["aria"]
    enriched["classTokens"] = parsed["classTokens"]
    enriched["styleMap"] = parsed["styleMap"]
    enriched["childTags"] = parsed["childTags"]
    enriched["descendantText"] = parsed["descendantText"]
    enriched["frameworkHints"] = parsed["frameworkHints"]
    enriched["inferred"] = parsed["inferred"]

    # Convenience mirrors for common rule access
    attrs = parsed["attributes"]
    enriched["id"] = attrs.get("id")
    enriched["name"] = attrs.get("name")
    enriched["type"] = attrs.get("type")
    enriched["title"] = attrs.get("title")
    enriched["alt"] = attrs.get("alt")
    enriched["role"] = attrs.get("role")
    enriched["placeholder"] = attrs.get("placeholder")
    enriched["href"] = attrs.get("href")
    enriched["onclick"] = attrs.get("onclick")
    enriched["className"] = attrs.get("class")

    return enriched


def enrich_steps_data(data: Any) -> Any:
    """
    Preserves original JSON structure.
    - If top-level is dict with page_url -> [steps], it enriches each step.
    - If top-level is list of steps, it enriches each step.
    - No merging or restructuring.
    """
    if isinstance(data, list):
        return [enrich_step(item) if isinstance(item, dict) else item for item in data]

    if isinstance(data, dict):
        updated: Dict[str, Any] = {}
        for key, value in data.items():
            if isinstance(value, list):
                updated[key] = [enrich_step(item) if isinstance(item, dict) else item for item in value]
            else:
                updated[key] = value
        return updated

    return data


def count_stats(data: Any) -> Tuple[int, int]:
    total = 0
    parsed = 0

    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                total += 1
                if item.get("outerHtmlParsed"):
                    parsed += 1
        return total, parsed

    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        total += 1
                        if item.get("outerHtmlParsed"):
                            parsed += 1
        return total, parsed

    return total, parsed


def main() -> None:
    # Change this path as needed
    steps_path = Path("output/steps/create-invoice-flow1/steps.json")

    if not steps_path.exists():
        raise FileNotFoundError(f"steps.json not found: {steps_path}")

    with steps_path.open("r", encoding="utf-8") as file:
        data = json.load(file)

    enriched_data = enrich_steps_data(data)

    with steps_path.open("w", encoding="utf-8") as file:
        json.dump(enriched_data, file, indent=2, ensure_ascii=False)

    total_steps, parsed_steps = count_stats(enriched_data)
    print(f"Updated file: {steps_path}")
    print(f"Total steps: {total_steps}")
    print(f"Parsed outerHTML: {parsed_steps}")


if __name__ == "__main__":
    main()