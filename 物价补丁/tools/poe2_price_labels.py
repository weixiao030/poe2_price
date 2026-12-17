"""Shared unique/tablet name labels and cleanup of previously generated forms."""
import re

PRICE_TEXT_RE = r"(?:<1|[0-9]+(?:\.[0-9]+)?)[CDE]"
MARKUP_TAG_RE = r"<[A-Za-z][A-Za-z0-9_:,()+\-\s]*>"
STYLED_PRICE_TEXT_RE = (
    rf"(?:{PRICE_TEXT_RE}"
    rf"|{MARKUP_TAG_RE}\{{{PRICE_TEXT_RE}\}}"
    rf"|{MARKUP_TAG_RE}\{{{MARKUP_TAG_RE}\{{{PRICE_TEXT_RE}\}}\}}"
    rf"|{MARKUP_TAG_RE}\{{{MARKUP_TAG_RE}\{{{MARKUP_TAG_RE}\{{{PRICE_TEXT_RE}\}}\}}\}})"
)
UNIQUE_SUFFIX_PRICE_RE = rf"\[<<{STYLED_PRICE_TEXT_RE}>>\]"
# Only unwrap a price field. A translated glossary link such as
# [3D模型|展示名] can contain a number and a currency letter by coincidence.
# v1.0.5 displayed up to three rarity-specific POE2 tablet quotes together.
_TABLET_RARITIES = rf"[普魔稀]{PRICE_TEXT_RE}(?:[ \t]+[普魔稀]{PRICE_TEXT_RE}){{0,2}}"
_MARKUP_PRICE = re.compile(
    rf"(\s*)\[(?:{STYLED_PRICE_TEXT_RE}|{_TABLET_RARITIES})\|(.+)\](\s*)", re.DOTALL
)
_SUFFIX = re.compile(
    rf"(?:{UNIQUE_SUFFIX_PRICE_RE}|\[{STYLED_PRICE_TEXT_RE}\| \]"
    rf"|<<\[{PRICE_TEXT_RE}\]>>|(?:\r?\n)?\[{PRICE_TEXT_RE}\]|={STYLED_PRICE_TEXT_RE})(?=\s*\Z)"
)


def strip_existing_price(name: str) -> str:
    # Most live DAT names have no annotation. On a repeat update remove only
    # complete labels, including mixed old and new layers. Keep the translation's
    # whitespace and decorations, even when there is a trailing line break.
    while "[" in name or "=" in name:
        suffix = _SUFFIX.search(name)
        if suffix:
            name = name[:suffix.start()] + name[suffix.end():]
            continue
        markup = _MARKUP_PRICE.fullmatch(name)
        if not markup:
            break
        name = "".join(markup.groups())
    return name


def format_unique_price_name(
    base_name: str, price: str, label_mode: str, *, styled_price: str = ""
) -> str:
    if label_mode in {"suffix", "compat"}:
        # POE1 易刷 removes a trailing bracket. Overlay keeps the right hand
        # side of [A|B] and trims it. Nesting <rare>{...} inside <<...>>
        # instead leaves markup in Overlay's query (its regex stops at '>').
        if label_mode == "suffix" and styled_price and styled_price != price:
            suffix = f"[{styled_price}| ]"
        else:
            suffix = f"[<<{price}>>]"
        end = len(base_name.rstrip())
        return base_name[:end] + suffix + base_name[end:]
    if label_mode == "markup":
        return f"[{styled_price or price}|{base_name}]"
    if label_mode == "newline":
        return f"{base_name}\n[{price}]"
    if label_mode == "overlay":
        return f"{base_name}<<[{price}]>>"
    return base_name
