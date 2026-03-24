import re
from typing import Any, Callable, Dict, List, Optional


RuleResult = Optional[Dict[str, str]]
ValidatorFn = Callable[[str, dict], Dict[str, Any]]


def normalize_text(value: str) -> str:
    return " ".join((value or "").split()).strip()


def normalize_step(step: dict) -> dict:
    return {
        "tag": (step.get("tagName") or step.get("rootTagFromHtml") or "").strip().lower(),
        "label": (step.get("label") or "").strip(),
        "text": (step.get("text") or "").strip(),
        "descendant_text": (step.get("descendantText") or "").strip(),
        "outer_html": step.get("outerHTML") or "",
        "attributes": step.get("attributes") or {},
        "dataset": step.get("dataset") or {},
        "aria": step.get("aria") or {},
        "class_tokens": step.get("classTokens") or [],
    }


def get_attr(step_data: dict, name: str) -> str:
    return (step_data.get("attributes") or {}).get(name, "").strip()


def get_xpath_tag(tag: str) -> str:
    tag = (tag or "*").strip().lower()
    if tag == "svg":
        return "*[local-name()='svg']"
    return tag or "*"


def escape_xpath_text(value: str) -> str:
    value = value or ""
    if "'" not in value:
        return f"'{value}'"
    if '"' not in value:
        return f'"{value}"'
    parts = value.split("'")
    return "concat(" + ', "\'", '.join(f"'{part}'" for part in parts) + ")"


def is_stable_value(value: str) -> bool:
    if not value:
        return False

    unstable_patterns = [
        r"^\d+$",
        r"^[a-f0-9]{8,}$",
        r".*ember\d+.*",
        r".*react-select.*-\d+.*",
        r".*mui-\d+.*",
        r".*ng-\w+.*",
        r".*css-[a-zA-Z0-9]+.*",
    ]
    return not any(re.match(pattern, value, re.IGNORECASE) for pattern in unstable_patterns)


def build_result(rule_name: str, xpath: str) -> Dict[str, str]:
    return {
        "rule_name": rule_name,
        "xpath": xpath,
    }


# -------------------------
# INPUT RULES
# -------------------------

def input_by_data_testid(step_data: dict) -> RuleResult:
    for attr_name in ["data-testid", "data-test", "data-qa", "testid"]:
        value = get_attr(step_data, attr_name)
        if value:
            return build_result(
                "input_by_data_testid",
                f"//input[@{attr_name}={escape_xpath_text(value)}]"
            )
    return None


def input_by_id(step_data: dict) -> RuleResult:
    element_id = get_attr(step_data, "id")
    if element_id and is_stable_value(element_id):
        return build_result(
            "input_by_id",
            f"//input[@id={escape_xpath_text(element_id)}]"
        )
    return None


def input_by_name(step_data: dict) -> RuleResult:
    name = get_attr(step_data, "name")
    if name and is_stable_value(name):
        return build_result(
            "input_by_name",
            f"//input[@name={escape_xpath_text(name)}]"
        )
    return None


def input_by_aria_label(step_data: dict) -> RuleResult:
    aria_label = get_attr(step_data, "aria-label")
    if aria_label:
        return build_result(
            "input_by_aria_label",
            f"//input[@aria-label={escape_xpath_text(aria_label)}]"
        )
    return None


def input_by_placeholder(step_data: dict) -> RuleResult:
    placeholder = get_attr(step_data, "placeholder")
    if placeholder:
        return build_result(
            "input_by_placeholder",
            f"//input[@placeholder={escape_xpath_text(placeholder)}]"
        )
    return None


def input_by_label_for(step_data: dict) -> RuleResult:
    label = step_data.get("label")
    if label:
        return build_result(
            "input_by_label_for",
            f"//input[@id=//label[normalize-space(.)={escape_xpath_text(label)}]/@for]"
        )
    return None


def input_by_label_following(step_data: dict) -> RuleResult:
    label = step_data.get("label")
    if label:
        return build_result(
            "input_by_label_following",
            f"//label[normalize-space(.)={escape_xpath_text(label)}]/following::input[1]"
        )
    return None


def input_by_type_and_name(step_data: dict) -> RuleResult:
    input_type = get_attr(step_data, "type")
    name = get_attr(step_data, "name")
    if input_type and name and is_stable_value(name):
        return build_result(
            "input_by_type_and_name",
            f"//input[@type={escape_xpath_text(input_type)} and @name={escape_xpath_text(name)}]"
        )
    return None


def input_by_type_and_label_context(step_data: dict) -> RuleResult:
    label = step_data.get("label")
    input_type = get_attr(step_data, "type")
    if label and input_type:
        return build_result(
            "input_by_type_and_label_context",
            f"//label[normalize-space(.)={escape_xpath_text(label)}]/following::input[@type={escape_xpath_text(input_type)}][1]"
        )
    return None


# -------------------------
# TEXTAREA RULES
# -------------------------

def textarea_by_data_testid(step_data: dict) -> RuleResult:
    for attr_name in ["data-testid", "data-test", "data-qa", "testid"]:
        value = get_attr(step_data, attr_name)
        if value:
            return build_result(
                "textarea_by_data_testid",
                f"//textarea[@{attr_name}={escape_xpath_text(value)}]"
            )
    return None


def textarea_by_id(step_data: dict) -> RuleResult:
    element_id = get_attr(step_data, "id")
    if element_id and is_stable_value(element_id):
        return build_result(
            "textarea_by_id",
            f"//textarea[@id={escape_xpath_text(element_id)}]"
        )
    return None


def textarea_by_name(step_data: dict) -> RuleResult:
    name = get_attr(step_data, "name")
    if name and is_stable_value(name):
        return build_result(
            "textarea_by_name",
            f"//textarea[@name={escape_xpath_text(name)}]"
        )
    return None


def textarea_by_aria_label(step_data: dict) -> RuleResult:
    aria_label = get_attr(step_data, "aria-label")
    if aria_label:
        return build_result(
            "textarea_by_aria_label",
            f"//textarea[@aria-label={escape_xpath_text(aria_label)}]"
        )
    return None


def textarea_by_placeholder(step_data: dict) -> RuleResult:
    placeholder = get_attr(step_data, "placeholder")
    if placeholder:
        return build_result(
            "textarea_by_placeholder",
            f"//textarea[@placeholder={escape_xpath_text(placeholder)}]"
        )
    return None


def textarea_by_label_for(step_data: dict) -> RuleResult:
    label = step_data.get("label")
    if label:
        return build_result(
            "textarea_by_label_for",
            f"//textarea[@id=//label[normalize-space(.)={escape_xpath_text(label)}]/@for]"
        )
    return None


def textarea_by_label_following(step_data: dict) -> RuleResult:
    label = step_data.get("label")
    if label:
        return build_result(
            "textarea_by_label_following",
            f"//label[normalize-space(.)={escape_xpath_text(label)}]/following::textarea[1]"
        )
    return None


# -------------------------
# SELECT RULES
# -------------------------

def select_by_data_testid(step_data: dict) -> RuleResult:
    for attr_name in ["data-testid", "data-test", "data-qa", "testid"]:
        value = get_attr(step_data, attr_name)
        if value:
            return build_result(
                "select_by_data_testid",
                f"//select[@{attr_name}={escape_xpath_text(value)}]"
            )
    return None


def select_by_id(step_data: dict) -> RuleResult:
    element_id = get_attr(step_data, "id")
    if element_id and is_stable_value(element_id):
        return build_result(
            "select_by_id",
            f"//select[@id={escape_xpath_text(element_id)}]"
        )
    return None


def select_by_name(step_data: dict) -> RuleResult:
    name = get_attr(step_data, "name")
    if name and is_stable_value(name):
        return build_result(
            "select_by_name",
            f"//select[@name={escape_xpath_text(name)}]"
        )
    return None


def select_by_aria_label(step_data: dict) -> RuleResult:
    aria_label = get_attr(step_data, "aria-label")
    if aria_label:
        return build_result(
            "select_by_aria_label",
            f"//select[@aria-label={escape_xpath_text(aria_label)}]"
        )
    return None


def select_by_label_for(step_data: dict) -> RuleResult:
    label = step_data.get("label")
    if label:
        return build_result(
            "select_by_label_for",
            f"//select[@id=//label[normalize-space(.)={escape_xpath_text(label)}]/@for]"
        )
    return None


def select_by_label_following(step_data: dict) -> RuleResult:
    label = step_data.get("label")
    if label:
        return build_result(
            "select_by_label_following",
            f"//label[normalize-space(.)={escape_xpath_text(label)}]/following::select[1]"
        )
    return None


# -------------------------
# BUTTON RULES
# -------------------------

def button_by_data_testid(step_data: dict) -> RuleResult:
    for attr_name in ["data-testid", "data-test", "data-qa", "testid"]:
        value = get_attr(step_data, attr_name)
        if value:
            return build_result(
                "button_by_data_testid",
                f"//button[@{attr_name}={escape_xpath_text(value)}]"
            )
    return None


def button_by_id(step_data: dict) -> RuleResult:
    element_id = get_attr(step_data, "id")
    if element_id and is_stable_value(element_id):
        return build_result(
            "button_by_id",
            f"//button[@id={escape_xpath_text(element_id)}]"
        )
    return None


def button_by_text(step_data: dict) -> RuleResult:
    text = normalize_text(step_data.get("text"))
    if text:
        return build_result(
            "button_by_text",
            f"//button[normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


def button_by_aria_label(step_data: dict) -> RuleResult:
    aria_label = get_attr(step_data, "aria-label")
    if aria_label:
        return build_result(
            "button_by_aria_label",
            f"//button[@aria-label={escape_xpath_text(aria_label)}]"
        )
    return None


def button_by_title(step_data: dict) -> RuleResult:
    title = get_attr(step_data, "title")
    if title:
        return build_result(
            "button_by_title",
            f"//button[@title={escape_xpath_text(title)}]"
        )
    return None


def button_by_type_and_text(step_data: dict) -> RuleResult:
    button_type = get_attr(step_data, "type")
    text = normalize_text(step_data.get("text"))
    if button_type and text:
        return build_result(
            "button_by_type_and_text",
            f"//button[@type={escape_xpath_text(button_type)} and normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


def button_by_role_and_text(step_data: dict) -> RuleResult:
    text = normalize_text(step_data.get("text"))
    if text:
        return build_result(
            "button_by_role_and_text",
            f"//*[@role='button' and normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


# -------------------------
# LINK RULES
# -------------------------

def link_button_by_aria_label(step_data: dict) -> RuleResult:
    aria_label = get_attr(step_data, "aria-label")
    if aria_label:
        return build_result(
            "link_button_by_aria_label",
            f"//a[@role='button' and @aria-label={escape_xpath_text(aria_label)}]"
        )
    return None


def link_button_by_title(step_data: dict) -> RuleResult:
    title = get_attr(step_data, "title")
    if title:
        return build_result(
            "link_button_by_title",
            f"//a[@role='button' and @title={escape_xpath_text(title)}]"
        )
    return None


def link_by_data_testid(step_data: dict) -> RuleResult:
    for attr_name in ["data-testid", "data-test", "data-qa", "testid"]:
        value = get_attr(step_data, attr_name)
        if value:
            return build_result(
                "link_by_data_testid",
                f"//a[@{attr_name}={escape_xpath_text(value)}]"
            )
    return None


def link_by_id(step_data: dict) -> RuleResult:
    element_id = get_attr(step_data, "id")
    if element_id and is_stable_value(element_id):
        return build_result(
            "link_by_id",
            f"//a[@id={escape_xpath_text(element_id)}]"
        )
    return None


def link_by_text(step_data: dict) -> RuleResult:
    text = normalize_text(step_data.get("text"))
    if text:
        return build_result(
            "link_by_text",
            f"//a[normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


def link_by_href(step_data: dict) -> RuleResult:
    href = get_attr(step_data, "href")
    if href:
        return build_result(
            "link_by_href",
            f"//a[@href={escape_xpath_text(href)}]"
        )
    return None


def link_by_aria_label(step_data: dict) -> RuleResult:
    aria_label = get_attr(step_data, "aria-label")
    if aria_label:
        return build_result(
            "link_by_aria_label",
            f"//a[@aria-label={escape_xpath_text(aria_label)}]"
        )
    return None


def link_by_title(step_data: dict) -> RuleResult:
    title = get_attr(step_data, "title")
    if title:
        return build_result(
            "link_by_title",
            f"//a[@title={escape_xpath_text(title)}]"
        )
    return None


def link_by_href_and_text(step_data: dict) -> RuleResult:
    href = get_attr(step_data, "href")
    text = normalize_text(step_data.get("text"))
    if href and text:
        return build_result(
            "link_by_href_and_text",
            f"//a[@href={escape_xpath_text(href)} and normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


# -------------------------
# IMG RULES
# -------------------------

def img_by_alt(step_data: dict) -> RuleResult:
    alt = get_attr(step_data, "alt")
    if alt:
        return build_result(
            "img_by_alt",
            f"//img[@alt={escape_xpath_text(alt)}]"
        )
    return None


def img_by_title(step_data: dict) -> RuleResult:
    title = get_attr(step_data, "title")
    if title:
        return build_result(
            "img_by_title",
            f"//img[@title={escape_xpath_text(title)}]"
        )
    return None


def img_by_id(step_data: dict) -> RuleResult:
    element_id = get_attr(step_data, "id")
    if element_id and is_stable_value(element_id):
        return build_result(
            "img_by_id",
            f"//img[@id={escape_xpath_text(element_id)}]"
        )
    return None


# -------------------------
# LI RULES
# -------------------------

def li_by_data_afr_label(step_data: dict) -> RuleResult:
    value = get_attr(step_data, "data-afr-label")
    if value:
        return build_result(
            "li_by_data_afr_label",
            f"//li[@role='option' and @data-afr-label={escape_xpath_text(value)}]"
        )
    return None


def li_by_data_afr_value(step_data: dict) -> RuleResult:
    value = get_attr(step_data, "data-afr-value")
    if value:
        return build_result(
            "li_by_data_afr_value",
            f"//li[@role='option' and @data-afr-value={escape_xpath_text(value)}]"
        )
    return None


def li_by_role_and_text(step_data: dict) -> RuleResult:
    text = normalize_text(step_data.get("text") or step_data.get("descendant_text"))
    if text:
        return build_result(
            "li_by_role_and_text",
            f"//li[@role='option' and normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


def li_by_text(step_data: dict) -> RuleResult:
    text = normalize_text(step_data.get("text") or step_data.get("descendant_text"))
    if text:
        return build_result(
            "li_by_text",
            f"//li[normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


# -------------------------
# DIV RULES
# -------------------------

def div_by_title_and_span_text(step_data: dict) -> RuleResult:
    title = get_attr(step_data, "title")
    text = normalize_text(step_data.get("text") or step_data.get("descendant_text"))
    if title and text:
        return build_result(
            "div_by_title_and_span_text",
            f"//div[@title={escape_xpath_text(title)} and .//span[normalize-space(.)={escape_xpath_text(text)}]]"
        )
    return None


def div_by_data_testid(step_data: dict) -> RuleResult:
    for attr_name in ["data-testid", "data-test", "data-qa", "testid"]:
        value = get_attr(step_data, attr_name)
        if value:
            return build_result(
                "div_by_data_testid",
                f"//div[@{attr_name}={escape_xpath_text(value)}]"
            )
    return None


def div_by_role_and_text(step_data: dict) -> RuleResult:
    text = normalize_text(step_data.get("text") or step_data.get("descendant_text"))
    if text:
        return build_result(
            "div_by_role_and_text",
            f"//div[@role='button' and normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


def div_by_aria_label(step_data: dict) -> RuleResult:
    aria_label = get_attr(step_data, "aria-label")
    if aria_label:
        return build_result(
            "div_by_aria_label",
            f"//div[@aria-label={escape_xpath_text(aria_label)}]"
        )
    return None


def div_by_text(step_data: dict) -> RuleResult:
    text = normalize_text(step_data.get("text") or step_data.get("descendant_text"))
    if text:
        return build_result(
            "div_by_text",
            f"//div[normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


def div_by_title(step_data: dict) -> RuleResult:
    title = get_attr(step_data, "title")
    if title:
        return build_result(
            "div_by_title",
            f"//div[@title={escape_xpath_text(title)}]"
        )
    return None


# -------------------------
# SPAN RULES
# -------------------------

def span_by_data_testid(step_data: dict) -> RuleResult:
    for attr_name in ["data-testid", "data-test", "data-qa", "testid"]:
        value = get_attr(step_data, attr_name)
        if value:
            return build_result(
                "span_by_data_testid",
                f"//span[@{attr_name}={escape_xpath_text(value)}]"
            )
    return None


def span_by_role_and_text(step_data: dict) -> RuleResult:
    text = normalize_text(step_data.get("text") or step_data.get("descendant_text"))
    if text:
        return build_result(
            "span_by_role_and_text",
            f"//span[@role='button' and normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


def span_by_aria_label(step_data: dict) -> RuleResult:
    aria_label = get_attr(step_data, "aria-label")
    if aria_label:
        return build_result(
            "span_by_aria_label",
            f"//span[@aria-label={escape_xpath_text(aria_label)}]"
        )
    return None


def span_by_text(step_data: dict) -> RuleResult:
    text = normalize_text(step_data.get("text") or step_data.get("descendant_text"))
    if text:
        return build_result(
            "span_by_text",
            f"//span[normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


def span_by_title(step_data: dict) -> RuleResult:
    title = get_attr(step_data, "title")
    if title:
        return build_result(
            "span_by_title",
            f"//span[@title={escape_xpath_text(title)}]"
        )
    return None


# -------------------------
# GENERIC RULES
# -------------------------

def generic_by_data_testid(step_data: dict) -> RuleResult:
    tag = get_xpath_tag(step_data.get("tag"))
    for attr_name in ["data-testid", "data-test", "data-qa", "testid"]:
        value = get_attr(step_data, attr_name)
        if value:
            return build_result(
                "generic_by_data_testid",
                f"//{tag}[@{attr_name}={escape_xpath_text(value)}]"
            )
    return None


def generic_by_id(step_data: dict) -> RuleResult:
    tag = get_xpath_tag(step_data.get("tag"))
    element_id = get_attr(step_data, "id")
    if element_id and is_stable_value(element_id):
        return build_result(
            "generic_by_id",
            f"//{tag}[@id={escape_xpath_text(element_id)}]"
        )
    return None


def generic_by_aria_label(step_data: dict) -> RuleResult:
    tag = get_xpath_tag(step_data.get("tag"))
    aria_label = get_attr(step_data, "aria-label")
    if aria_label:
        return build_result(
            "generic_by_aria_label",
            f"//{tag}[@aria-label={escape_xpath_text(aria_label)}]"
        )
    return None


def generic_by_title(step_data: dict) -> RuleResult:
    tag = get_xpath_tag(step_data.get("tag"))
    title = get_attr(step_data, "title")
    if title:
        return build_result(
            "generic_by_title",
            f"//{tag}[@title={escape_xpath_text(title)}]"
        )
    return None


def generic_by_role_and_text(step_data: dict) -> RuleResult:
    tag = get_xpath_tag(step_data.get("tag"))
    role = get_attr(step_data, "role")
    text = normalize_text(step_data.get("text") or step_data.get("descendant_text"))
    if role and text:
        return build_result(
            "generic_by_role_and_text",
            f"//{tag}[@role={escape_xpath_text(role)} and normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


def generic_by_text(step_data: dict) -> RuleResult:
    raw_tag = (step_data.get("tag") or "").strip().lower()
    text = normalize_text(step_data.get("text") or step_data.get("descendant_text"))

    if text:
        if raw_tag == "svg":
            return build_result(
                "generic_by_text",
                f"//*[local-name()='svg' and .//*[normalize-space(.)={escape_xpath_text(text)}]]"
            )

        tag = get_xpath_tag(step_data.get("tag"))
        return build_result(
            "generic_by_text",
            f"//{tag}[normalize-space(.)={escape_xpath_text(text)}]"
        )
    return None


RULES_BY_TAG = {
    "input": [
        "input_by_data_testid",
        "input_by_id",
        "input_by_name",
        "input_by_aria_label",
        "input_by_placeholder",
        "input_by_label_for",
        "input_by_label_following",
        "input_by_type_and_name",
        "input_by_type_and_label_context",
    ],
    "textarea": [
        "textarea_by_data_testid",
        "textarea_by_id",
        "textarea_by_name",
        "textarea_by_aria_label",
        "textarea_by_placeholder",
        "textarea_by_label_for",
        "textarea_by_label_following",
    ],
    "select": [
        "select_by_data_testid",
        "select_by_id",
        "select_by_name",
        "select_by_aria_label",
        "select_by_label_for",
        "select_by_label_following",
    ],
    "button": [
        "button_by_data_testid",
        "button_by_id",
        "button_by_text",
        "button_by_aria_label",
        "button_by_title",
        "button_by_type_and_text",
        "button_by_role_and_text",
    ],
    "a": [
        "link_button_by_aria_label",
        "link_button_by_title",
        "link_by_data_testid",
        "link_by_id",
        "link_by_text",
        "link_by_href",
        "link_by_aria_label",
        "link_by_title",
        "link_by_href_and_text",
    ],
    "img": [
        "img_by_alt",
        "img_by_title",
        "img_by_id",
    ],
    "li": [
        "li_by_data_afr_label",
        "li_by_data_afr_value",
        "li_by_role_and_text",
        "li_by_text",
    ],
    "div": [
        "div_by_title_and_span_text",
        "div_by_data_testid",
        "div_by_role_and_text",
        "div_by_aria_label",
        "div_by_text",
        "div_by_title",
    ],
    "span": [
        "span_by_data_testid",
        "span_by_role_and_text",
        "span_by_aria_label",
        "span_by_text",
        "span_by_title",
    ],
    "*": [
        "generic_by_data_testid",
        "generic_by_id",
        "generic_by_aria_label",
        "generic_by_title",
        "generic_by_role_and_text",
        "generic_by_text",
    ],
}


RULE_FUNCTIONS = {
    "input_by_data_testid": input_by_data_testid,
    "input_by_id": input_by_id,
    "input_by_name": input_by_name,
    "input_by_aria_label": input_by_aria_label,
    "input_by_placeholder": input_by_placeholder,
    "input_by_label_for": input_by_label_for,
    "input_by_label_following": input_by_label_following,
    "input_by_type_and_name": input_by_type_and_name,
    "input_by_type_and_label_context": input_by_type_and_label_context,

    "textarea_by_data_testid": textarea_by_data_testid,
    "textarea_by_id": textarea_by_id,
    "textarea_by_name": textarea_by_name,
    "textarea_by_aria_label": textarea_by_aria_label,
    "textarea_by_placeholder": textarea_by_placeholder,
    "textarea_by_label_for": textarea_by_label_for,
    "textarea_by_label_following": textarea_by_label_following,

    "select_by_data_testid": select_by_data_testid,
    "select_by_id": select_by_id,
    "select_by_name": select_by_name,
    "select_by_aria_label": select_by_aria_label,
    "select_by_label_for": select_by_label_for,
    "select_by_label_following": select_by_label_following,

    "button_by_data_testid": button_by_data_testid,
    "button_by_id": button_by_id,
    "button_by_text": button_by_text,
    "button_by_aria_label": button_by_aria_label,
    "button_by_title": button_by_title,
    "button_by_type_and_text": button_by_type_and_text,
    "button_by_role_and_text": button_by_role_and_text,

    "link_button_by_aria_label": link_button_by_aria_label,
    "link_button_by_title": link_button_by_title,
    "link_by_data_testid": link_by_data_testid,
    "link_by_id": link_by_id,
    "link_by_text": link_by_text,
    "link_by_href": link_by_href,
    "link_by_aria_label": link_by_aria_label,
    "link_by_title": link_by_title,
    "link_by_href_and_text": link_by_href_and_text,

    "img_by_alt": img_by_alt,
    "img_by_title": img_by_title,
    "img_by_id": img_by_id,

    "li_by_data_afr_label": li_by_data_afr_label,
    "li_by_data_afr_value": li_by_data_afr_value,
    "li_by_role_and_text": li_by_role_and_text,
    "li_by_text": li_by_text,

    "div_by_title_and_span_text": div_by_title_and_span_text,
    "div_by_data_testid": div_by_data_testid,
    "div_by_role_and_text": div_by_role_and_text,
    "div_by_aria_label": div_by_aria_label,
    "div_by_text": div_by_text,
    "div_by_title": div_by_title,

    "span_by_data_testid": span_by_data_testid,
    "span_by_role_and_text": span_by_role_and_text,
    "span_by_aria_label": span_by_aria_label,
    "span_by_text": span_by_text,
    "span_by_title": span_by_title,

    "generic_by_data_testid": generic_by_data_testid,
    "generic_by_id": generic_by_id,
    "generic_by_aria_label": generic_by_aria_label,
    "generic_by_title": generic_by_title,
    "generic_by_role_and_text": generic_by_role_and_text,
    "generic_by_text": generic_by_text,
}


def get_rules_for_tag(tag: str) -> List[str]:
    tag_rules = RULES_BY_TAG.get(tag, [])
    generic_rules = RULES_BY_TAG.get("*", [])
    return tag_rules + generic_rules


def generate_rule_based_xpath(step: dict, validator: ValidatorFn) -> Dict[str, Any]:
    step_data = normalize_step(step)
    attempted_rules: List[Dict[str, Any]] = []

    for rule_name in get_rules_for_tag(step_data["tag"]):
        rule_func = RULE_FUNCTIONS.get(rule_name)
        if not rule_func:
            continue

        result = rule_func(step_data)
        if not result:
            continue

        xpath = result["xpath"]
        validation = validator(xpath, step)

        attempted_rules.append({
            "rule_name": rule_name,
            "xpath": xpath,
            "validation": validation,
        })

        if validation.get("is_valid"):
            return {
                "status": "success",
                "source": "rule",
                "rule_name": rule_name,
                "xpath": xpath,
                "attempted_rules": attempted_rules,
            }

    return {
        "status": "failed",
        "source": "rule",
        "xpath": None,
        "attempted_rules": attempted_rules,
    }


def apply_xpath_to_step(step: dict, xpath_result: Dict[str, Any]) -> dict:
    if xpath_result.get("status") == "success":
        step["xpath"] = xpath_result.get("xpath")
        step["xpathSource"] = xpath_result.get("source")
        step["xpathRule"] = xpath_result.get("rule_name")
        step["xpathStatus"] = "success"
    else:
        step["xpath"] = None
        step["xpathStatus"] = "failed"
    return step