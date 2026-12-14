from django import template
from django.template.loader import render_to_string
from django.utils.safestring import SafeString
from justhtml import JustHTML, SanitizationPolicy, UrlPolicy, UrlRule
from justhtml.transforms import EditAttrs
from markdown import markdown as render_markdown
from markdown.extensions.toc import TocExtension

from grandchallenge.core.utils.tag_substitutions import TagSubstitution

register = template.Library()

CLEAN_ALLOWED_TAGS = frozenset(
    {
        "a",
        "abbr",
        "acronym",
        "b",
        "blockquote",
        "br",
        "code",
        "col",
        "del",
        "div",
        "em",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "i",
        "img",
        "li",
        "ol",
        "p",
        "pre",
        "span",
        "strike",
        "strong",
        "sub",
        "table",
        "tbody",
        "thead",
        "td",
        "th",
        "tr",
        "u",
        "ul",
        "video",
    }
)
CLEAN_ALLOWED_ATTRIBUTES = {  # noqa: B916
    "*": ["class", "data-bs-toggle", "id", "style", "role"],
    "a": ["href", "title", "target", "rel", "data-bs-target"],
    "abbr": ["title"],
    "acronym": ["title"],
    "img": ["height", "src", "width"],
    # For bootstrap tables: https://getbootstrap.com/docs/4.3/content/tables/
    "th": ["scope", "colspan"],
    "td": ["colspan"],
    "video": ["src", "loop", "controls", "poster"],
}
CLEAN_ALLOWED_CSS_PROPERTIES = frozenset({"height", "width"})
CLEAN_ALLOW_RULES = {  # noqa: B916
    key: UrlRule(allowed_schemes=frozenset({"http", "https", "mailto"}))
    for key in {
        ("a", "href"),
        ("img", "src"),
        ("video", "src"),
        ("video", "poster"),
    }
}


@register.filter
def clean(html: str, *, no_tags=False, link_blank_target=False):
    """Sanitizes untrusted html"""
    if no_tags:
        allowed_tags = frozenset()
        allowed_attributes = {}
        allowed_css_properties = frozenset()
        allow_rules = {}
    else:
        allowed_tags = CLEAN_ALLOWED_TAGS
        allowed_attributes = CLEAN_ALLOWED_ATTRIBUTES
        allowed_css_properties = CLEAN_ALLOWED_CSS_PROPERTIES
        allow_rules = CLEAN_ALLOW_RULES

    if link_blank_target:
        blank_link_selector = "a"
    else:
        blank_link_selector = "a[target=_blank]"

    policy = SanitizationPolicy(
        allowed_tags=allowed_tags,
        allowed_attributes=allowed_attributes,
        allowed_css_properties=allowed_css_properties,
        url_policy=UrlPolicy(allow_rules=allow_rules),
    )

    cleaned_html = JustHTML(
        html=html,
        fragment=True,
        policy=policy,
        transforms=[
            EditAttrs(blank_link_selector, _enforce_blank_link),
            EditAttrs("img", EnsureClasses(["img-fluid"])),
            EditAttrs("blockquote", EnsureClasses(["blockquote"])),
            EditAttrs(
                "table",
                EnsureClasses(["table", "table-hover", "table-borderless"]),
            ),
            EditAttrs("thead", EnsureClasses(["table-light"])),
            EditAttrs("code", EnsureClasses(["codehilite"])),
        ],
    ).to_html(pretty=False)

    from django.utils.safestring import (  # noqa I251: we're sure that the strings are safe here as they have been cleaned
        mark_safe,
    )

    return mark_safe(cleaned_html)


def _enforce_blank_link(node):
    attrs = dict(node.attrs) if node.attrs else {}
    rel = attrs.get("rel", "")
    tokens = rel.split() if rel else []

    if "noopener" not in tokens:
        tokens.append("noopener")

    attrs["rel"] = " ".join(tokens)
    attrs["target"] = "_blank"
    return attrs


class EnsureClasses:
    def __init__(self, ensure_classes):
        self._ensure_classes = ensure_classes

    def __call__(self, node):
        attrs = dict(node.attrs) if node.attrs else {}
        klas = attrs.get("class", "")
        classes = klas.split() if klas else []

        for ensure_class in self._ensure_classes:
            if ensure_class not in classes:
                classes.append(ensure_class)

        attrs["class"] = " ".join(classes)
        return attrs


@register.filter
def md2email_html(markdown: str | None):
    """Converts markdown to clean html intended for emailing"""
    return md2html(
        markdown,
        link_blank_target=True,
        create_permalink_for_headers=False,
        process_youtube_tags=False,
    )


YOUTUBE_TAG_SUBSTITUTION = TagSubstitution(
    tag_name="youtube",
    replacement=lambda youtube_id: render_to_string(
        "grandchallenge/partials/youtube_embed.html",
        context={
            "youtube_id": youtube_id,
        },
    ),
)


@register.filter
def md2html(
    markdown: str | None,
    *,
    link_blank_target=False,
    create_permalink_for_headers=True,
    process_youtube_tags=True,
):
    """Convert markdown to clean html"""

    extensions = [
        "markdown.extensions.attr_list",
        "markdown.extensions.codehilite",
        "markdown.extensions.fenced_code",
        "markdown.extensions.md_in_html",
        "markdown.extensions.sane_lists",
        "markdown.extensions.tables",
        "pymdownx.betterem",
        "pymdownx.magiclink",
        "pymdownx.tasklist",
        "pymdownx.tilde",
    ]
    extension_configs = {
        "markdown.extensions.codehilite": {
            "wrapcode": False,
        }
    }

    if create_permalink_for_headers:
        extensions.append(
            TocExtension(
                permalink=True,
                permalink_class="headerlink text-muted small ps-1",
            )
        )

    html = render_markdown(
        text=markdown or "",
        extensions=extensions,
        extension_configs=extension_configs,
        tab_length=2,
    )

    cleaned_html = clean(html=html, link_blank_target=link_blank_target)

    post_processors = []

    if process_youtube_tags:
        post_processors.append(YOUTUBE_TAG_SUBSTITUTION)

    for processor in post_processors:
        cleaned_html = processor(cleaned_html)

    if not isinstance(cleaned_html, SafeString):
        raise RuntimeError("Markdown rendering failed to produce a SafeString")

    return cleaned_html
