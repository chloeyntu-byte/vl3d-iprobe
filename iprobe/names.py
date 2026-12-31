"""Name normalisation between a netlist and a layout: case, separators, bus brackets, device
prefixes added by netlisters and suffixes added when a device is drawn as several copies."""
from __future__ import division

import re

_BUS = re.compile(r'[<\[\(]\s*(\d+(?::\d+)?)\s*[>\]\)]')
_COPY = re.compile(r'^(.+?)(?:==|__|[._@])(\d+)$')
_PREFIX = set('XMRCLDQI')
_MEMO = {}


def segment(name):
    """One path segment in canonical spelling: upper case, ``A[3]`` / ``A(3)`` / ``A\\<3\\>`` -> ``A<3>``."""
    got = _MEMO.get(name)
    if got is None:
        s = str(name or '').strip().replace('\\', '').lstrip('|')
        if '[' in s or '(' in s or '<' in s:
            s = _BUS.sub(r'<\1>', s)
        if len(_MEMO) > 200000:
            _MEMO.clear()
        got = _MEMO[name] = s.upper()
    return got


def split_path(path):
    """``GM/MN1`` / ``GM.MN1`` / ``/GM|MN1`` -> canonical segments ('/' wins; '.' only when no '/')."""
    s = str(path or '').strip().replace('\\', '')
    if '/' in s:
        parts = s.split('/')
    elif '|' in s.strip('|'):
        parts = s.split('|')
    else:
        parts = [s]
    return [segment(p) for p in parts if p.strip('| ')]


def expand_dots(segments):
    """Flat netlists join levels with '.': the alternative reading of a one-segment path."""
    if len(segments) == 1 and '.' in segments[0]:
        return [p for p in segments[0].split('.') if p]
    return None


def flat_bus(seg):
    """``A<3>`` -> ``A_3``: the spelling of a bus bit after a name map."""
    return re.sub(r'<(\d+)>', r'_\1', seg) if '<' in seg else seg


def bare(seg):
    """Without the element letter a netlister puts in front (``XMN1`` -> ``MN1``), or None."""
    return seg[1:] if len(seg) > 1 and seg[0] in _PREFIX else None


def copy_of(seg):
    """``MN1.2`` / ``MN1_2`` / ``MN1==2`` -> ``MN1`` (a drawn copy of a multiplied device), or None."""
    m = _COPY.match(seg)
    return m.group(1) if m else None


def keys(seg):
    """[(key, level)] spellings of one segment; a lower level is the better evidence."""
    out = [(seg, 0)]
    f = flat_bus(seg)
    if f != seg:
        out.append((f, 1))
    b = bare(seg)
    if b:
        out.append((b, 2))
        fb = flat_bus(b)
        if fb != b:
            out.append((fb, 3))
    return out


def same(a, b):
    """Match level of two canonical segments (0 = identical) or None."""
    if a == b:
        return 0
    best = None
    for ka, la in keys(a):
        for kb, lb in keys(b):
            # stripping a prefix from both sides would match XA with RA
            if ka == kb and not (la >= 2 and lb >= 2):
                level = max(la, lb)
                best = level if best is None else min(best, level)
    return best


class PathIndex(object):
    """Hierarchical names of another tool (an LVS source), looked up by the names of the simulation netlist.

    Every level may be spelled differently on its own: an element letter on one side (``XCU`` = ``CU``), bus bits,
    case. Copies of a multiplied device that the other tool lists one by one (``XCU``, ``XCU__2``, ...) are found
    under the name of the device."""

    def __init__(self, table):
        self.root = {}
        for path, value in table.items():
            node = self.root
            for seg in path.split('/'):
                node = node.setdefault(flat_bus(seg), {})
            node.setdefault('', []).extend(v for v in value if v not in node.get('', ()))

    @staticmethod
    def _step(node, seg):
        seg = flat_bus(seg)
        if seg in node:
            return seg
        plain = bare(seg)
        hits = [k for k in node if k and bare(k) == seg]
        if not hits and plain and plain in node:
            hits = [plain]
        return hits[0] if len(hits) == 1 else None

    def get(self, segs, copies=False, taken=()):
        """Values at a path, or None. ``copies``: add those of ``<name>__2`` ...; ``taken``: sibling names that are
        devices of their own."""
        node = self.root
        for seg in segs[:-1]:
            key = self._step(node, seg)
            if key is None:
                return None
            node = node[key]
        key = self._step(node, segs[-1])
        if key is None:
            return None
        out = list(node[key].get('', ()))
        if copies:
            taken = set(flat_bus(t) for t in taken)
            for k, sub in node.items():
                if k and k != key and k not in taken and bare(k) not in taken and copy_of(k) == key:
                    out += [v for v in sub.get('', ()) if v not in out]
        return out or None


def drawn_layer(session, rect):
    """The name the layout file gives the layer of an index rectangle; the technology may know it under another."""
    shape = int(session.ix.r_shape[rect])
    return str(session.layout.shape_layer[shape]) if shape >= 0 else session.ix.layers[int(session.ix.r_layer[rect])].name


def layer_names(session):
    """``{name in the layout: name in the technology}`` of the drawn layers the technology calls otherwise."""
    out = {}
    for name in sorted(set(session.layout.shape_layer)):
        layer = session.tech.layer(name)
        if layer is not None and layer.name.upper() != name.upper():
            out[name] = layer.name
    return out


def layers_left_out(session):
    """Drawn layers the technology does not know, most shapes first: a missing metal silently opens its nets."""
    from probecore.techio.mapping import _non_conductor_name
    known = set(n.upper() for n in session.tech.layers) | set(session.tech.aliases)
    count = {}
    for name, purpose in zip(session.layout.shape_layer, session.layout.shape_purpose):
        if name.upper() not in known and purpose not in ('pin', 'label', 'text', 'boundary') and not _non_conductor_name(name):
            count[name] = count.get(name, 0) + 1
    return sorted(count.items(), key=lambda r: -r[1])
