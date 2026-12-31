"""A plugin's icon: plugin.json's `icon`, a path inside the plugin's
folder to an SVG or a PNG.

Rules: at most 64 KB; a PNG is square and between 16 and 512 pixels; an SVG has an svg root, no DOCTYPE or entity, and
nothing that runs or reaches out (script, foreignObject, on* attributes, javascript: or any outside address, a <use> of
another file). `problem` says what is wrong, for check; `served` gives the bytes the page may show: a PNG as it is,
an SVG with whatever could run taken out, so that an icon never executes anything.
"""
import re
import struct
from pathlib import Path

MAX_BYTES = 64 * 1024
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
SVG_NAMESPACE = '{http://www.w3.org/2000/svg}'
SKIP_TAGS = {'script', 'foreignobject', 'iframe', 'object', 'embed', 'audio', 'video', 'canvas', 'a', 'set', 'animate', 'animatetransform', 'animatemotion'}


def _path(folder, value):
    """The file `value` names inside `folder` (never a link, never outside it), or None."""
    if not isinstance(value, str) or not value or len(value) > 200 or value.startswith(('/', '\\')) or '\x00' in value or ':' in value:
        return None
    base = Path(folder).resolve()
    parts = Path(value.replace('\\', '/')).parts
    if not parts or '..' in parts:
        return None
    current = base
    for part in parts:
        current = current / part
        if current.is_symlink():
            return None
    try:
        resolved = current.resolve()
    except OSError:
        return None
    if base not in resolved.parents or not resolved.is_file():
        return None
    return resolved


def _png_size(data):
    if not data.startswith(PNG_SIGNATURE) or data[12:16] != b'IHDR':
        return None
    return struct.unpack('>II', data[16:24])


def _local_name(tag):
    return tag.rsplit('}', 1)[-1].lower() if isinstance(tag, str) else ''


def _parse_svg(text):
    import xml.etree.ElementTree as ET
    if re.search(r'<!(DOCTYPE|ENTITY)', text, re.I):
        raise ValueError('an SVG icon has no DOCTYPE or entity')
    return ET.fromstring(text)


def _unsafe(element):
    """What in this element could run or reach out; '' for nothing."""
    name = _local_name(element.tag)
    if name in SKIP_TAGS:
        return '<%s>' % name
    for key, value in element.attrib.items():
        key = _local_name(key)
        text = str(value).strip().lower()
        if key.startswith('on'):
            return key + ' attribute'
        if key == 'href' and not text.startswith('#'):
            return 'an href that leaves the file'
        if 'javascript:' in text or re.search(r'url\(\s*[\'"]?(?!#)', text) and key in ('fill', 'stroke', 'style', 'filter', 'clip-path', 'mask'):
            return 'an address in ' + key
    return ''


def problem(folder, value):
    """What is wrong with the icon `value` of the plugin in `folder` (one sentence), or None."""
    path = _path(folder, value)
    if path is None:
        return 'the icon must be a file inside the plugin folder'
    kind = path.suffix.lower()
    if kind not in ('.svg', '.png'):
        return 'the icon must be an SVG or a PNG'
    if path.stat().st_size > MAX_BYTES:
        return 'the icon is %d KB; at most 64 KB' % (path.stat().st_size // 1024 + 1)
    data = path.read_bytes()
    if kind == '.png':
        size = _png_size(data)
        if size is None:
            return 'the icon is not a PNG'
        if size[0] != size[1] or not 16 <= size[0] <= 512:
            return 'the PNG icon must be square, 16 to 512 pixels (it is %d x %d)' % size
        return None
    try:
        root = _parse_svg(data.decode('utf-8'))
    except (ValueError, UnicodeDecodeError, Exception) as error:   # noqa: BLE001 - any parse failure
        return 'the SVG icon cannot be read (%s)' % str(error)[:60]
    if _local_name(root.tag) != 'svg':
        return 'the icon is not an SVG'
    for element in root.iter():
        found = _unsafe(element)
        if found:
            return 'the SVG icon has %s; take it out' % found
    return None


def served(folder, value):
    """(content type, bytes) the page may show, or None for no usable icon. An SVG comes back without anything that could run."""
    path = _path(folder, value)
    if path is None or problem_light(path):
        return None
    data = path.read_bytes()
    if path.suffix.lower() == '.png':
        return 'image/png', data
    import xml.etree.ElementTree as ET
    root = _parse_svg(data.decode('utf-8'))
    for parent in list(root.iter()):
        for child in list(parent):
            if _local_name(child.tag) in SKIP_TAGS:
                parent.remove(child)
        for key in list(parent.attrib):
            if _local_name(key).startswith('on') or (_local_name(key) == 'href' and not str(parent.attrib[key]).strip().startswith('#')):
                del parent.attrib[key]
            elif 'javascript:' in str(parent.attrib[key]).lower():
                del parent.attrib[key]
    ET.register_namespace('', 'http://www.w3.org/2000/svg')
    return 'image/svg+xml', ET.tostring(root, encoding='utf-8')


def problem_light(path):
    """The size and format checks only (what served needs before reading)."""
    if path.suffix.lower() not in ('.svg', '.png') or path.stat().st_size > MAX_BYTES:
        return True
    if path.suffix.lower() == '.png':
        size = _png_size(path.read_bytes())
        return size is None or size[0] != size[1] or not 16 <= size[0] <= 512
    return False
