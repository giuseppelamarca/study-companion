"""Make a model-written SVG safe to show in a browser.

An SVG can carry scripts, event handlers and links to other sites. The pictures here are
written by a model, so before one is stored it is parsed and rebuilt from a list of
allowed drawing elements and attributes; anything else is dropped. The page also shows
them through <img>, where browsers never run scripts, and serves them with a strict
Content-Security-Policy: three layers, so one mistake is not enough.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
MAX_CHARS = 200_000

ALLOWED_ELEMENTS = {
    "svg", "g", "defs", "use", "symbol", "title", "desc", "style",
    "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "text", "tspan",
    "linearGradient", "radialGradient", "stop", "clipPath", "mask", "pattern", "marker",
    "filter", "feGaussianBlur", "feOffset", "feBlend", "feColorMatrix", "feMerge",
    "feMergeNode", "feFlood", "feComposite", "feDropShadow", "feTurbulence",
    "feDisplacementMap",
    "animate", "animateTransform", "animateMotion", "mpath", "set",
}
LINK_ATTRIBUTES = {"href", f"{{{XLINK_NS}}}href"}
URL_REFERENCE = re.compile(r"url\(\s*['\"]?\s*([^)'\"\s]*)", re.IGNORECASE)


class UnsafeSvg(ValueError):
    pass


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _safe_css(css: str) -> bool:
    lowered = css.lower()
    if "@import" in lowered or "expression(" in lowered or "javascript:" in lowered:
        return False
    return all(ref.startswith("#") for ref in URL_REFERENCE.findall(css))


def _clean(element: ET.Element) -> None:
    for child in list(element):
        if not isinstance(child.tag, str) or not child.tag.startswith(f"{{{SVG_NS}}}"):
            element.remove(child)  # comments, processing instructions, foreign elements
            continue
        name = _local(child.tag)
        if name not in ALLOWED_ELEMENTS:
            element.remove(child)  # script, foreignObject, image, a, iframe, ...
            continue
        if name == "style" and not _safe_css(child.text or ""):
            element.remove(child)
            continue
        _clean(child)

    for attribute in list(element.attrib):
        value = element.attrib[attribute]
        name = _local(attribute).lower()
        if name.startswith("on"):
            del element.attrib[attribute]
        elif attribute in LINK_ATTRIBUTES:
            if not value.strip().startswith("#"):
                del element.attrib[attribute]
        elif "{" in attribute and not attribute.startswith(f"{{{XLINK_NS}}}"):
            del element.attrib[attribute]  # attributes from other namespaces
        elif "javascript:" in value.lower() or not _safe_css(value):
            del element.attrib[attribute]
        elif name in ("attributename",) and value.lower() in ("href", "xlink:href"):
            del element.attrib[attribute]  # <set attributeName="href" to="javascript:...">


def sanitize(svg: str) -> str:
    """Return a cleaned SVG document, or raise UnsafeSvg if it cannot be used at all."""
    svg = svg.strip()
    if not svg:
        raise UnsafeSvg("empty")
    if len(svg) > MAX_CHARS:
        raise UnsafeSvg(f"too large ({len(svg)} characters)")
    if re.search(r"<!(DOCTYPE|ENTITY)", svg, re.IGNORECASE):
        raise UnsafeSvg("DOCTYPE and ENTITY declarations are not allowed")
    try:
        root = ET.fromstring(svg)
    except ET.ParseError as exc:
        raise UnsafeSvg(f"not valid XML: {exc}") from exc
    if root.tag != f"{{{SVG_NS}}}svg":
        raise UnsafeSvg("the root element is not an SVG element in the SVG namespace")
    if not root.get("viewBox"):
        raise UnsafeSvg("missing viewBox")

    _clean(root)
    for attribute in [a for a in root.attrib if _local(a) in ("width", "height")]:
        del root.attrib[attribute]  # the page decides the size; the viewBox keeps the shape

    ET.register_namespace("", SVG_NS)
    ET.register_namespace("xlink", XLINK_NS)
    return ET.tostring(root, encoding="unicode")
