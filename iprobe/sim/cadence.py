"""Testbench cellview -> Spectre netlist, through the design environment's own netlister (batch, read-only)."""
from __future__ import print_function

import os
import re
import shutil
from xml.etree import ElementTree

from .tools import ToolError

HERE = os.path.dirname(os.path.abspath(__file__))
_NAME = re.compile(r'^[\w.$:+#-]+$')


def _quote(text):
    return 'nil' if text is None else '"%s"' % text.replace('\\', '\\\\').replace('"', '\\"')


def split_cellview(text):
    parts = [p for p in text.split('/') if p]
    if len(parts) not in (2, 3) or not all(_NAME.match(p) for p in parts):
        raise ToolError('give the testbench as library/cell or library/cell/view, not "%s"' % text)
    return tuple(parts + [None])[:3]


def netlist(tools, testbench, workdir, cds_lib, test=None, corner=None, timeout=1800):
    """Netlist `testbench`. Returns the netlist file and what was found on the way."""
    library, cell, view = split_cellview(testbench)
    if not cds_lib or not os.path.isfile(cds_lib):
        raise ToolError('--cds-lib is needed and must exist: it says where the libraries are')
    folder = os.path.join(workdir, 'netlister')
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    os.makedirs(os.path.join(folder, 'tmp'))
    with open(os.path.join(folder, 'cds.lib'), 'w') as fh:
        fh.write('INCLUDE "%s"\n' % os.path.abspath(cds_lib))
    info = os.path.join(folder, 'info.txt')
    spec = [('lib', library), ('cell', cell), ('view', view), ('test', test),
            ('project', os.path.join(folder, 'project')), ('info', info)]
    with open(os.path.join(folder, 'job.il'), 'w') as fh:
        fh.write('ipSpec = list(nil %s)\n' % ' '.join("'%s %s" % (k, _quote(v)) for k, v in spec))
        fh.write('load(%s)\n' % _quote(os.path.join(HERE, 'skill', 'netlist_tb.il')))
        fh.write('errset(ipRun() t)\nexit(0)\n')
    env = {'HOME': folder}                             # no personal start-up files, no traces in the user's home
    for name in ('TMPDIR', 'TMP', 'TEMP', 'CDS_TMP_DIR'):
        env[name] = os.path.join(folder, 'tmp')
    display = tools.settings.get('display')
    if display:
        env['DISPLAY'] = env['CDS_NOGRAPH_DISPLAY'] = display
    log = os.path.join(folder, 'console.log')
    code = tools.run('virtuoso', ['-nograph', '-nocdsinit', '-replay', 'job.il', '-log', 'netlister.log'],
                     folder, log, timeout, env)
    said = {}
    if os.path.isfile(info):
        with open(info, errors='replace') as fh:
            for line in fh:
                key, _, value = line.rstrip('\n').partition(' ')
                said.setdefault(key, []).append(value)
    if 'ERROR' in said:
        raise ToolError('%s: %s (log: %s)' % (testbench, '; '.join(said['ERROR']),
                                              os.path.join(folder, 'netlister.log')))
    source = None
    if 'DONE' in said and 'NETLISTDIR' in said:
        source = os.path.join(said['NETLISTDIR'][0], 'input.scs')
    if source is None or not os.path.isfile(source):
        raise ToolError('the netlister did not produce a netlist (exit code %d); see %s' % (code, log))
    target = os.path.join(workdir, 'netlist')
    if os.path.isdir(target):
        shutil.rmtree(target)
    shutil.copytree(os.path.dirname(source), target, ignore=shutil.ignore_patterns('ihnl', 'map', 'amap'))
    variables, corners = read_setup(os.path.join(said.get('VIEWPATH', [''])[0], 'maestro.sdb'))
    chosen = None
    if corner:
        chosen = next((c for c in corners if c['name'] == corner), None)
        if chosen is None:
            raise ToolError('there is no corner %s; corners: %s'
                            % (corner, ', '.join(c['name'] for c in corners) or 'none'))
    return {'netlist': os.path.join(target, 'input.scs'), 'library': library, 'cell': cell, 'view': said['VIEW'][0],
            'test': (said.get('TEST') or [None])[0], 'tests': said.get('TESTNAME', []), 'corner': chosen,
            'corners': corners, 'variables': variables}


def _text(node):
    return (node.text or '').strip().strip('"').strip() if node is not None else ''


def _variables(node):
    return dict((_text(v), _text(v.find('value'))) for v in node.findall('vars/var') if v.get('enabled', '1') == '1')


def read_setup(path):
    """(global variables, corners) of a maestro view from its set-up file.

    A corner is {'name', 'enabled', 'variables', 'models'}; its models are its own and those of its model group, as
    (file, section). The netlist of a test does not carry the values of the global variables.
    """
    active = None
    if os.path.isfile(path):
        try:
            active = ElementTree.parse(path).getroot().find('active')
        except ElementTree.ParseError as error:
            raise ToolError('the set-up of the maestro view cannot be read: %s' % error)
    if active is None:
        return {}, []

    def models(node):
        out = []
        for model in node.findall('models/model') if node is not None else ():
            if model.get('enabled', '1') == '1' and _text(model.find('modelfile')):
                out.append((_text(model.find('modelfile')), _text(model.find('modelsection')) or None))
        return out

    groups = dict((_text(g), models(g)) for g in active.findall('modelgroups/modelgroup'))
    rows = []
    for node in active.findall('corners/corner'):
        if _text(node) == '_default':
            continue
        rows.append({'name': _text(node), 'enabled': node.get('enabled', '1') == '1',
                     'variables': _variables(node),
                     'models': models(node) + groups.get(_text(node.find('modelgroupname')), [])})
    return _variables(active), rows
