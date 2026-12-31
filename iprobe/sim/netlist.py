"""Read the *design* part of a Spectre netlist: instances, subcircuits, connectivity.

Only what is needed to know which instance connects to which net. Model libraries are never parsed:
a master that is not a subcircuit of the design itself is a device, and its terminal names come from
the simulator afterwards. The Spectre language is covered as netlisters and people write it; sections
in SPICE language are covered for the usual element cards.
"""
from __future__ import print_function

import os
import re

ANALYSES = frozenset('''ac acmatch alter altergroup check checklimit cosim dc dcmatch envlp hb hbac hbnoise hbsp
hbstb hbxf info loadpull lf montecarlo noise options pac pdisto pnoise psp pss pstb pxf pz qpac qpnoise qpsp qpss
qpxf reliability set shell sp stb sweep tdr thermal tran uti xf sens print assert paramtest'''.split())

# terminal names of the common primitives, used only when the simulator did not report them
PRIMITIVE_TERMINALS = {
    'resistor': ('1', '2'), 'capacitor': ('1', '2'), 'inductor': ('1', '2'), 'phy_res': ('1', '2', 'b'),
    'iprobe': ('in', 'out'), 'vsource': ('p', 'n'), 'isource': ('sink', 'src'), 'bsource': ('p', 'n'),
    'diode': ('a', 'c'), 'port': ('p', 'n'), 'relay': ('t1', 't2', 'ps', 'ns'),
    'vcvs': ('p', 'n', 'ps', 'ns'), 'vccs': ('sink', 'src', 'ps', 'ns'),
    'ccvs': ('p', 'n'), 'cccs': ('sink', 'src'),
}
ELEMENTS = frozenset(PRIMITIVE_TERMINALS) | frozenset(('mutual_inductor', 'nport', 'tline', 'mtline', 'delay', 'ind', 'svcvs',
                                                      'svccs', 'cccs', 'ccvs', 'pvcvs', 'pvccs', 'winding', 'core'))
PRIMITIVE_KIND = {
    'resistor': 'res', 'phy_res': 'res', 'capacitor': 'cap', 'inductor': 'ind', 'diode': 'diode', 'bjt': 'bjt',
    'port': 'port', 'vbic': 'bjt', 'hbt': 'bjt', 'mextram': 'bjt', 'juncap': 'diode', 'dio500': 'diode',
}
_MOS = re.compile(r'^(bsim|mos|psp|ekv|hisim|b3soi|bsimsoi|utsoi|hvmos|ldmos|tft|bta)', re.I)


class NetlistError(Exception):
    pass


def primitive_kind(name):
    """'mos', 'res', … for a simulator primitive; 'other' when it is not one of the usual kinds."""
    name = (name or '').lower()
    if name in PRIMITIVE_KIND:
        return PRIMITIVE_KIND[name]
    if _MOS.match(name):
        return 'mos'
    if name.startswith('bjt'):
        return 'bjt'
    return 'other'


def unescape(name):
    return re.sub(r'\\(.)', r'\1', name)


def escape(name):
    """A hierarchical name as a Spectre statement needs it (separators '.' and ':' stay)."""
    return re.sub(r'([^A-Za-z0-9_.:!$])', r'\\\1', name)


class Statement(object):
    __slots__ = ('text', 'first', 'last', 'lang')

    def __init__(self, text, first, last, lang):
        self.text, self.first, self.last, self.lang = text, first, last, lang


def _strip_comment(line, lang):
    """The line without its trailing comment. Quotes are respected ("//" occurs in paths)."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch == '"':
            quote = ch
        elif ch == '/' and line[i:i + 2] == '//':
            return line[:i]
        elif ch == '$' and lang == 'spice' and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def statements(text):
    """Logical statements with their line ranges (0-based, inclusive) and the language they are in."""
    out = []
    lines = text.split('\n')
    lang = 'spectre'
    current = None                                     # [parts, first, last]
    joining = False
    for number, raw in enumerate(lines):
        line = raw.rstrip('\r')
        head = line.lstrip()
        if not joining and head.startswith('*'):
            continue
        line = _strip_comment(line, lang)
        body = line.strip()
        if not body:
            joining = False
            continue
        if joining or (body.startswith('+') and current is not None):
            part = body[1:] if body.startswith('+') and not joining else body
        else:
            if current is not None:
                out.append(Statement(' '.join(current[0]), current[1], current[2], current[3]))
            current = [[], number, number, lang]
            part = body
        joining = part.endswith('\\') and not part.endswith('\\\\')
        if joining:
            part = part[:-1].rstrip()
        current[0].append(part)
        current[2] = number
        if not joining:
            m = re.match(r'(?i)^\.?simulator\s+lang\s*=\s*(\w+)', ' '.join(current[0]))
            if m:
                lang = m.group(1).lower()
    if current is not None:
        out.append(Statement(' '.join(current[0]), current[1], current[2], current[3]))
    return out


def split_words(text):
    """Split at blanks outside quotes, brackets and parentheses; a parenthesised node list stays one word."""
    words, buf, depth, quote, i = [], [], 0, None, 0
    while i < len(text):
        ch = text[i]
        if ch == '\\' and i + 1 < len(text):
            buf.append(text[i:i + 2])
            i += 2
            continue
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in '"\'':
            quote = ch
            buf.append(ch)
        elif ch in '([{':
            if ch == '(' and depth == 0 and buf and not re.search(r'=\s*[^\s]*$|[-+*/]$', ''.join(buf)):
                words.append(''.join(buf))             # name(nodes)
                buf = []
            depth += 1
            buf.append(ch)
        elif ch in ')]}':
            depth -= 1
            buf.append(ch)
        elif ch.isspace() and depth <= 0:
            if buf:
                words.append(''.join(buf))
                buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        words.append(''.join(buf))
    merged = []                                        # "a = b" and "a= b" become one word
    for w in words:
        if merged and (w.startswith('=') or merged[-1].endswith('=')) and not w.startswith('=='):
            merged[-1] += w
        else:
            merged.append(w)
    return merged


def _params(words):
    out = {}
    for w in words:
        if '=' in w:
            key, value = w.split('=', 1)
            out[key] = value
    return out


class Instance(object):
    __slots__ = ('name', 'nodes', 'master', 'params', 'conditional')

    def __init__(self, name, nodes, master, params, conditional=False):
        self.name, self.nodes, self.master, self.params = name, nodes, master, params
        self.conditional = conditional


class Subckt(object):
    def __init__(self, name, ports, inline=False, parent=None, source=''):
        self.name, self.ports, self.inline, self.parent, self.source = name, ports, inline, parent, source
        self.instances, self.params, self.locals = [], {}, {}

    def lookup(self, name):
        scope = self
        while scope is not None:
            if name in scope.locals:
                return scope.locals[name]
            scope = scope.parent
        return None


class Analysis(object):
    __slots__ = ('name', 'type', 'nodes', 'params', 'source')

    def __init__(self, name, kind, nodes, params, source):
        self.name, self.type, self.nodes, self.params, self.source = name, kind, nodes, params, source


class Design(object):
    """The design part of a netlist: `top` is the testbench level."""

    def __init__(self):
        self.top = Subckt('', [], source='')
        self.globals = ['0']
        self.analyses = []
        self.ic_nodes = []
        self.files = []                                # design files, main file first
        self.libraries = []                            # (path, section) that were not read
        self.missing_files = []
        self.edits = {}                                # path -> [(first, last, kind, text)], see deck.py
        self.notes = []
        self.dut_statement = {}                        # top-level instance name -> (path, first, last)

    def is_global(self, net):
        return net in self.globals or net.endswith('!')


_LIB = re.compile(r'(?im)^\s*(library\s+\w+|section\s*=?\s*\w+|\.lib\s+\S+|\.endl\b)')
_MODEL = re.compile(r'(?im)^\s*(\.?model\s+\S+\s+\w+|(inline\s+)subckt\b)')


def _looks_like_library(path):
    """A file with sections or model cards describes devices, not the design."""
    try:
        with open(path, 'r', errors='replace') as fh:
            text = fh.read(4000000)
    except (OSError, IOError):
        return True
    return bool(_LIB.search(text) or _MODEL.search(text))


def _only_primitives(path, include_dirs):
    """A file that defines subcircuits made of simulator elements only: models of coils, resistors, capacitors.

    Foundries ship these without sections or model cards. A circuit file instantiates process devices, and those have
    names that are defined elsewhere."""
    probe = Parser(include_dirs)
    probe.structure_only = True
    try:
        probe.parse_file(path)
    except NetlistError:
        return False
    top = probe.design.top
    subs = list(top.locals.values())
    if not subs or top.instances or probe.design.analyses:
        return False
    behavioural = False                                 # compact models written in Verilog-A next to the subcircuits
    for name in probe.design.files:
        with open(name, 'r', errors='replace') as fh:
            behavioural = behavioural or 'ahdl_include' in fh.read()
    while subs:
        sub = subs.pop()
        subs += list(sub.locals.values())
        for inst in sub.instances:
            known = inst.master.lower() in ELEMENTS or sub.lookup(inst.master) is not None
            if not known and not behavioural:
                return False
    return True


def _words_nodes(words):
    """(nodes, rest) after the instance name."""
    if words and words[0].startswith('('):
        inner = words[0][1:-1] if words[0].endswith(')') else words[0][1:]
        return [unescape(n) for n in split_words(inner)], words[1:]
    plain = [w for w in words if '=' not in w]
    return [unescape(n) for n in plain[:-1]], plain[-1:] + [w for w in words if '=' in w]


class Parser(object):
    def __init__(self, include_dirs=(), design_files=()):
        self.design = Design()
        self.include_dirs = [os.path.abspath(d) for d in include_dirs]
        self.design_patterns = list(design_files)
        self._stack = []
        self.structure_only = False                     # follow every include, decide nothing

    # ---- files --------------------------------------------------------------------------------------
    def _find(self, name, base):
        name = os.path.expanduser(os.path.expandvars(name))
        for folder in [base] + self.include_dirs:
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                return os.path.abspath(path)
        return None

    def parse_file(self, path):
        path = os.path.abspath(path)
        if path in self._stack:
            return
        if len(self._stack) > 20:
            raise NetlistError('includes are nested too deeply at %s' % os.path.basename(path))
        try:
            with open(path, 'r', errors='replace') as fh:
                text = fh.read()
        except (OSError, IOError) as error:
            raise NetlistError('cannot read the netlist %s: %s' % (path, error.strerror))
        if path not in self.design.files:
            self.design.files.append(path)
        self._stack.append(path)
        self._parse(text, path)
        self._stack.pop()

    def _include(self, words, params, path, st):
        name = words[1].strip('"\'')
        section = params.get('section')
        found = self._find(name, os.path.dirname(path))
        if found is None:
            if name not in self.design.missing_files:
                self.design.missing_files.append(name)
            return
        forced = any(p in found for p in self.design_patterns)
        if self.structure_only:
            forced = not section
        if not forced and (section or _looks_like_library(found) or
                           _only_primitives(found, self.include_dirs)):
            entry = (found, section)
            if entry not in self.design.libraries:
                self.design.libraries.append(entry)
            self._edit(path, st, 'library', found)
            return
        self._edit(path, st, 'include', found)
        self.parse_file(found)

    def _edit(self, path, st, kind, value):
        self.design.edits.setdefault(path, []).append((st.first, st.last, kind, value))

    # ---- statements ---------------------------------------------------------------------------------
    def _parse(self, text, path):
        design = self.design
        scope, depth_if, skip_braces = design.top, 0, 0
        for st in statements(text):
            body = st.text.strip()
            if skip_braces:                            # inside "sweep … { … }": analyses only
                skip_braces += body.count('{') - body.count('}')
                self._edit(path, st, 'drop', '')
                continue
            if st.lang == 'spice' or body.startswith('.'):
                scope = self._spice(body, st, path, scope)
                continue
            low = body.split(None, 1)[0].lower() if body else ''
            if low in ('if', 'else', '}', '{') or body.startswith('if('):
                depth_if += body.count('{') - body.count('}')
                rest = re.sub(r'^\s*\}?\s*(else)?\s*(if\s*\(.*?\))?\s*\{?', '', body).rstrip('}').strip()
                if not rest:
                    continue
                body = rest                            # "if (x) R1 (a b) resistor r=1"
            words = split_words(body.rstrip('{ '))
            if not words:
                continue
            key = words[0].lower()
            params = _params(words)
            if key == 'simulator':
                continue
            if key == 'include' and len(words) > 1:
                self._include(words, params, path, st)
            elif key == 'ahdl_include':
                continue
            elif key == 'global':
                for w in words[1:]:
                    if unescape(w) not in design.globals:
                        design.globals.append(unescape(w))
            elif key == 'parameters':
                values = [(w.split('=', 1) + [''])[:2] for w in words[1:]]     # a bare name has no value yet
                scope.params.update((unescape(n), v) for n, v in values)
                if scope is design.top:
                    self._edit(path, st, 'parameters', values)
            elif key in ('subckt', 'inline'):
                scope = self._open(words, path, scope)
            elif key == 'ends':
                scope = scope.parent or design.top
            elif key in ('save', 'saveoptions'):
                if scope is design.top:
                    self._edit(path, st, 'drop', '')
            elif key in ('ic', 'nodeset'):
                if key == 'ic':
                    design.ic_nodes.extend(unescape(k) for k in params)
            elif key in ('model', 'library', 'section', 'endsection', 'endlibrary', 'statistics', 'real', 'return',
                         'protect', 'unprotect', 'export', 'correlate', 'vary', 'truncate', 'function', 'local'):
                continue
            else:
                if self._instance_or_analysis(words, params, st, path, scope, depth_if > 0) and '{' in body:
                    skip_braces = body.count('{') - body.count('}')

    def _open(self, words, path, scope):
        inline = words[0].lower() == 'inline'
        words = words[2:] if inline else words[1:]
        name = unescape(words[0])
        ports = words[1:]
        if ports and ports[0].startswith('('):
            ports = split_words(ports[0].strip('()'))
        sub = Subckt(name, [unescape(p) for p in ports if '=' not in p], inline, scope, path)
        scope.locals[name] = sub
        return sub

    def _instance_or_analysis(self, words, params, st, path, scope, conditional):
        """True when the statement was an analysis (which may open a block)."""
        design = self.design
        nodes, rest = _words_nodes(words[1:])
        if not rest:
            return False
        master = unescape(rest[0])
        name = unescape(words[0])
        if scope is design.top and master.lower() in ANALYSES and scope.lookup(master) is None:
            design.analyses.append(Analysis(name, master.lower(), nodes, params, path))
            if master.lower() == 'options':
                self._edit(path, st, 'options', '')
            else:
                self._edit(path, st, 'drop', '')
            return True
        scope.instances.append(Instance(name, nodes, master, params, conditional))
        if scope is design.top:
            design.dut_statement[name] = (path, st.first, st.last)
        return False

    def _spice(self, body, st, path, scope):
        design = self.design
        words = split_words(re.sub(r'\s*=\s*', '=', body))
        if not words:
            return scope
        key = words[0].lower()
        params = dict((k.lower(), v) for k, v in _params(words).items())
        plain = [w.lower() for w in words[1:] if '=' not in w]
        if key == '.subckt':
            sub = Subckt(plain[0], plain[1:], False, scope, path)
            sub.params.update(params)
            scope.locals[plain[0]] = sub
            return sub
        if key == '.ends':
            return scope.parent or design.top
        if key in ('.include', '.inc'):
            self._include(words, params, path, st)
        elif key == '.global':
            design.globals.extend(p for p in plain if p not in design.globals)
        elif key in ('.param', '.parameters'):
            scope.params.update(params)
        elif key in ('.tran', '.ac', '.dc', '.op', '.save', '.print', '.probe', '.plot', '.noise', '.option',
                     '.options', '.measure', '.meas', '.end'):
            if key == '.tran':
                numbers = plain + ['0'] * 4
                design.analyses.append(Analysis('tran', 'tran', [], {'stop': numbers[1]}, path))
            if key not in ('.option', '.options'):
                self._edit(path, st, 'drop', '')
        elif not key.startswith('.'):
            count = {'x': len(plain) - 1, 'm': 4, 'j': 3, 'r': 2, 'c': 2, 'l': 2, 'd': 2, 'v': 2, 'i': 2,
                     'q': 4 if len(plain) > 4 else 3, 'e': 4, 'g': 4, 'f': 2, 'h': 2}.get(key[0])
            if count is None or len(plain) < min(count, 2):
                return scope
            master = plain[count] if len(plain) > count else ''
            fixed = {'r': 'resistor', 'c': 'capacitor', 'l': 'inductor', 'v': 'vsource', 'i': 'isource',
                     'e': 'vcvs', 'g': 'vccs', 'f': 'cccs', 'h': 'ccvs'}.get(key[0])
            scope.instances.append(Instance(key, plain[:count], fixed or master, params))
            if scope is design.top:
                design.dut_statement[key] = (path, st.first, st.last)
        return scope


def parse(path, include_dirs=(), design_files=()):
    """Parse the design part of a netlist file. `design_files` are path fragments that are never libraries."""
    parser = Parser(include_dirs, design_files)
    parser.parse_file(path)
    return parser.design


# ---- numbers -------------------------------------------------------------------------------------------
_SUFFIX = {'T': 1e12, 'G': 1e9, 'M': 1e6, 'K': 1e3, 'k': 1e3, '_': 1.0, '%': 1e-2, 'c': 1e-2, 'm': 1e-3,
           'u': 1e-6, 'n': 1e-9, 'p': 1e-12, 'f': 1e-15, 'a': 1e-18}
_NUMBER = re.compile(r'(?<![\w.])(\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)([TGMKkcmunpfa%]?)(?![\w.])')
_WORD = re.compile(r'[A-Za-z_]\w*')
_SAFE = {'int': int, 'floor': lambda x: float(int(x // 1)), 'ceil': lambda x: float(-int(-x // 1)), 'max': max,
         'min': min, 'abs': abs, 'round': round, 'sqrt': lambda x: x ** 0.5, 'pow': pow}


def evaluate(text, env=None, depth=0):
    """A number from a parameter expression, or None when it is beyond simple arithmetic."""
    if isinstance(text, (int, float)):
        return float(text)
    if text is None or depth > 20:
        return None
    text = text.strip().strip("'").strip()
    if not text or not re.match(r"^[\w\s.+\-*/()%,<>=!]*$", text):
        return None
    env = env or {}
    names = {}

    def number(m):
        return repr(float(m.group(1)) * _SUFFIX.get(m.group(2), 1.0))

    body = _NUMBER.sub(number, text)
    for word in set(_WORD.findall(re.sub(r'\d+\.?\d*[eE][-+]?\d+', ' ', body))):
        if word in _SAFE:
            continue
        value = evaluate(env[word], env, depth + 1) if word in env and env[word] != text else None
        if value is None:
            return None
        names[word] = value
    try:
        scope = dict(_SAFE)
        scope.update(names)
        return float(eval(body, {'__builtins__': {}}, scope))  # noqa: the character set and names are checked above
    except Exception:
        return None
