"""Build a self-contained Draw page from this run's verified outline paths."""

from base64 import b64encode
from hashlib import sha256
import xml.etree.ElementTree as ET

from svg_export import SVG_NS, _root_geometry


_SVG = "{%s}" % SVG_NS
_ODF = "urn:oasis:names:tc:opendocument:xmlns:"
_NAMESPACES = {"office": "office", "draw": "drawing", "style": "style",
               "svg": "svg-compatible", "fo": "xsl-fo-compatible"}


def _objects(group, parents=()):
    for child in group:
        if child.tag == _SVG + "g":
            yield from _objects(child, (*parents, child))
        elif child.tag != _SVG + "defs":
            yield parents, child


def _layers(root):
    # Keep paint order. Only adjacent non-label geometry may share a frame.
    # Each label retains all its enclosing transforms, styles and clips.
    definitions = list(root.iter(_SVG + "defs"))
    layer = None
    for parents, node in _objects(root):
        label = node.get("aria-label")
        if label is not None:
            if (not label.strip() or node.tag != _SVG + "path"
                    or node.findtext(_SVG + "title") != label or not node.get("d")):
                raise ValueError("invalid outlined label")
        if label is not None or layer is None:
            if layer is not None:
                yield None, layer
            layer = ET.Element(root.tag, root.attrib)
            layer.extend(definitions)
            copies = {}
        parent = layer
        for group in parents:
            if group not in copies:
                copies[group] = ET.SubElement(parent, group.tag, group.attrib)
            parent = copies[group]
        parent.append(node)
        if label is not None:
            yield label, layer
            layer = None
    if layer is not None:
        yield None, layer


def draw_copy(outlined, detail):
    """Use Draw object titles. Direct SVG import discards path accessibility metadata."""
    if sha256(outlined).hexdigest() != detail["sha256"]:
        raise ValueError("outline changed before Draw export")
    root = ET.fromstring(outlined)
    w, h, _ = _root_geometry(root)
    doc = ET.Element("office:document", {
        **{"xmlns:" + key: _ODF + value + ":1.0" for key, value in _NAMESPACES.items()},
        "office:version": "1.3", "office:mimetype": "application/vnd.oasis.opendocument.graphics",
    })
    # Draw ignores the page layout without the common styles section.
    ET.SubElement(doc, "office:styles")
    styles = ET.SubElement(doc, "office:automatic-styles")
    layout = ET.SubElement(styles, "style:page-layout", {"style:name": "Page"})
    ET.SubElement(layout, "style:page-layout-properties", {
        "fo:margin": "0mm", "fo:page-width": f"{w:g}mm", "fo:page-height": f"{h:g}mm",
        "style:print-orientation": "landscape" if w >= h else "portrait",
    })
    style = ET.SubElement(styles, "style:style", {"style:name": "Layer", "style:family": "graphic"})
    ET.SubElement(style, "style:graphic-properties", {"draw:fill": "none", "draw:stroke": "none"})
    masters = ET.SubElement(doc, "office:master-styles")
    ET.SubElement(masters, "style:master-page", {"style:name": "Master", "style:page-layout-name": "Page"})
    drawing = ET.SubElement(ET.SubElement(doc, "office:body"), "office:drawing")
    page = ET.SubElement(drawing, "draw:page", {"draw:name": "Figure", "draw:master-page-name": "Master"})
    labels = 0
    for i, (label, layer) in enumerate(_layers(root), 1):
        # Draw measures inclusive endpoints in 1/100 mm. Match its direct
        # SVG import so the last coordinate falls at the same page boundary.
        frame = ET.SubElement(page, "draw:frame", {
            "draw:name": f"Layer-{i}", "draw:style-name": "Layer", "draw:layer": "layout",
            "svg:x": "0mm", "svg:y": "0mm",
            "svg:width": f"{w-.01:.2f}mm", "svg:height": f"{h-.01:.2f}mm",
        })
        image = ET.SubElement(frame, "draw:image", {"draw:mime-type": "image/svg+xml"})
        payload = ET.tostring(layer, encoding="utf-8")
        ET.SubElement(image, "office:binary-data").text = b64encode(payload).decode("ascii")
        if label is not None:
            ET.SubElement(frame, "svg:title").text = label
            labels += 1
    if not labels or labels != detail["labels"]:
        raise ValueError("Draw label count mismatch")
    data = ET.tostring(doc, encoding="utf-8", xml_declaration=True)
    return data, dict(name="figure.draw.fodg", status="titled_outlines", labels=labels,
                      sha256=sha256(data).hexdigest(), outline_sha256=detail["sha256"])
