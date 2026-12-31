"""Write the simulation deck: the testbench as it is, one transient, every device terminal current saved.

The user's files are never changed. Files that need an edit (analyses and save statements removed,
relative paths made absolute) are copied to the work directory; everything else is referenced.
"""
from __future__ import print_function

import os
import re

from .netlist import PRIMITIVE_TERMINALS, NetlistError, _params, escape, evaluate, split_words

# transient parameters of the testbench that are not carried over: they select output, not accuracy
_TRAN_DROP = frozenset('''stop outputstart strobeperiod strobedelay strobeoutput strobestep strobefreq strobestart
strobestop strobetimes skipstart skipstop skipcount write writefinal annotate annotateic annotatedigits save nestlvl
oppoint infonames infotimes infotime_pair compression compvabstol compiabstol compreltol complvl saveperiod
saveclock savetime savefile ckptperiod actimes acnames title flushpoints flushtime flushofftime progress_t progress_p
noisefmax noisefmin noisescale noiseseed noisetmin noiseon noiseoff trannoisemethod emirformat emirfile
emirstart emirstop emirtimewindows recover paramset param param_vec param_file sub mod dev param_step'''.split())
_OPTION_DROP = frozenset('''save currents nestlvl subcktprobelvl pwr rawfmt rawfile saveahdlvars savefilter useterms
redundant_currents sensfile psfversion checklimitdest'''.split())


class Tran(object):
    """The transient that will run, and where each setting came from."""

    def __init__(self):
        self.stop = self.output_start = None
        self.params = {}                               # everything else, as text
        self.f0_hint = None
        self.source = 'defaults'
        self.kick = None                               # (node, node, amperes, seconds)
        self.notes = []


def number(text, env, what):
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    value = evaluate(text.strip('[]"\' ').split(',')[0].split()[0] if text.strip('[]"\' ') else None, env)
    if value is None:
        raise NetlistError('cannot evaluate %s = %s' % (what, text))
    return value


def plan_tran(design, stop=None, maxstep=None, errpreset=None, f0=None, keep=None, kick=None, method=None,
              default_stop=5e-8, periods=3):
    """Choose the transient. The testbench's own settings win over the defaults; the caller's over both."""
    env = design.top.params
    tran = Tran()
    own = next((a for a in design.analyses if a.type == 'tran'), None)
    if own is not None:
        tran.source = 'testbench'
        own_stop = own.params.get('stop')
        own_stop = number(own_stop, env, 'tran stop') if own_stop else None
        for key, value in own.params.items():
            if key not in _TRAN_DROP:
                tran.params[key] = value
        if stop is not None:
            tran.stop = stop
        elif own_stop is not None and own_stop > default_stop:
            tran.stop = default_stop
            tran.notes.append('the testbench asks for %.4g s; stopped at %.4g s (use --stop to change it)'
                              % (own_stop, default_stop))
        else:
            tran.stop = own_stop
    if tran.stop is None:
        tran.stop = stop if stop is not None else default_stop
    if not tran.stop > 0:
        raise NetlistError('the transient stop time must be positive')

    periodic = next((a for a in design.analyses if a.type in ('hb', 'pss') and
                     ('fundfreqs' in a.params or 'fund' in a.params or 'period' in a.params)), None)
    if f0 is not None:
        tran.f0_hint = f0
    elif periodic is not None:
        try:
            if 'period' in periodic.params:
                tran.f0_hint = 1.0 / number(periodic.params['period'], env, 'pss period')
            else:
                tran.f0_hint = number(periodic.params.get('fundfreqs') or periodic.params['fund'], env, 'fundamental')
        except (NetlistError, ZeroDivisionError) as error:
            tran.notes.append('fundamental frequency not taken from the testbench: %s' % error)
    if maxstep is not None:
        tran.params['maxstep'] = repr(maxstep)
    elif 'maxstep' not in tran.params and tran.f0_hint:
        tran.params['maxstep'] = '%.4g' % (0.05 / tran.f0_hint)
        tran.notes.append('maxstep = 1/20 of the expected period')
    if errpreset:
        tran.params['errpreset'] = errpreset
    if method:
        tran.params['method'] = method
    if own is None:                                    # trapezoidal ringing can double small device currents
        tran.params.setdefault('errpreset', 'conservative')
        tran.params.setdefault('method', 'gear2only')
    tran.params.setdefault('errpreset', 'moderate')

    slow, longest = [], 1.0 / tran.f0_hint if tran.f0_hint else 0.0
    for inst in design.top.instances:                  # stimuli that hardly move within this transient
        if inst.master in ('vsource', 'isource', 'port') and inst.params.get('type', '').strip('"') != 'dc':
            freq, period = (evaluate(inst.params[k], env) if k in inst.params else None for k in ('freq', 'period'))
            period = 1.0 / freq if freq else period
            if period and period > tran.stop:
                slow.append('%s (%.3g s)' % (inst.name, period))
            elif period:
                longest = max(longest, period)
    if slow:
        tran.notes.append('the transient is shorter than one period of the stimulus: ' + ', '.join(slow[:6]))
    if keep is None:                                   # enough settled time to judge steady state on
        keep = 0.4 * tran.stop
        if tran.f0_hint:
            keep = min(keep, 60.0 / tran.f0_hint)
        keep = max(keep, min(0.8 * tran.stop, (periods + 0.5) * longest))  # a few whole periods, or none can be recognised
    tran.output_start = max(0.0, tran.stop - keep)

    if kick is not None:
        tran.kick = kick
    elif periodic is not None and len(periodic.nodes) >= 2 and not design.ic_nodes:
        width = 0.5 / tran.f0_hint if tran.f0_hint else 1e-10
        tran.kick = (periodic.nodes[0], periodic.nodes[1], 1e-3, width)
        tran.notes.append('the testbench has a steady-state oscillator analysis and no initial condition: '
                          'a 1 mA start pulse between %s and %s was added' % tuple(periodic.nodes[:2]))
    return tran


def _absolute_strings(text, folder):
    """Quoted relative file names that exist next to the source file become absolute."""
    def fix(m):
        name = m.group(1)
        if name and not os.path.isabs(name) and '$' not in name:
            path = os.path.join(folder, name)
            if os.path.exists(path):
                return '"%s"' % os.path.abspath(path)
        return m.group(0)
    return re.sub(r'"([^"\n]*)"', fix, text)


def copy_design(design, folder, drop_models=False, variables=None):
    """Write edited copies of the design files; returns the name of the copy of the main file.

    `drop_models`: True leaves out every model library, a list of files only those. `variables` replace the
    values of top-level parameters where the netlist declares them.
    """
    names = {}
    for i, path in enumerate(design.files):
        names[path] = 'design%s.scs' % ('' if i == 0 else '_%d' % i)
    for path in design.files:
        with open(path, 'r', errors='replace') as fh:
            text = fh.read()
        lines = _absolute_strings(text, os.path.dirname(path)).split('\n')
        for first, last, kind, value in design.edits.get(path, []):
            if kind == 'library' and not (drop_models is True or
                                          any(os.path.samefile(value, m) for m in drop_models or ())):
                continue
            if kind == 'parameters' and not any(n in (variables or {}) for n, _ in value):
                continue
            original = lines[first:last + 1]
            lines[first:last + 1] = ['// iprobe: ' + l for l in original]
            if kind == 'include':
                lines[last] += '\ninclude "%s"' % names[value]
            elif kind == 'parameters':
                lines[last] += '\nparameters ' + ' '.join(
                    '%s=%s' % (n, variables.get(n, v)) if variables.get(n, v) else n for n, v in value)
            elif kind == 'options':
                joined = ' '.join(l.strip().rstrip('\\').rstrip() for l in original)
                words = split_words(joined)
                kept = [w for w in words if '=' not in w or w.split('=', 1)[0] not in _OPTION_DROP]
                if len(_params(kept)) > 0:
                    lines[last] += '\n' + ' '.join(kept)
        with open(os.path.join(folder, names[path]), 'w') as fh:
            if path == design.files[0] and not text.lstrip().startswith('simulator') and path.endswith(
                    ('.sp', '.cir', '.spi', '.ckt')):
                fh.write('simulator lang=spice\n')
            fh.write('\n'.join(lines) + '\n')
    return names[design.files[0]]


def write(design, dut, tran, folder, variables=None, known=None, models=(), drop_models=False, save_voltages=True):
    """Write deck.scs and the files it includes into `folder`; returns the deck path.

    `variables` are set for this run; `known` holds the parameters the netlist itself declares.
    """
    main = copy_design(design, folder, drop_models, variables)
    out = ['simulator lang=spectre', '// written by iprobe.sim: testbench copy + all device terminal currents']
    variables = dict(variables or {})
    known = design.top.params if known is None else known
    fresh = sorted(set(variables) - set(known) - {'temp', 'tnom'})
    if fresh:
        out.append('parameters ' + ' '.join('%s=%s' % (n, variables[n]) for n in fresh))
    for path, section in models:
        out.append('include "%s"%s' % (os.path.abspath(path), ' section=%s' % section if section else ''))
    out.append('include "%s"' % main)
    out.append('simulator lang=spectre')
    for name in ('temp', 'tnom'):
        if name in variables:                          # simulator options, set by whatever the netlist holds
            out.append('iprobe_set_%s alter param=%s value=%s' % (name, name, variables[name]))
    if tran.kick:
        a, b, amps, width = tran.kick
        out.append('iprobe_kick (%s %s) isource type=pulse val0=0 val1=%g delay=%g rise=%g fall=%g width=%g'
                   % (escape(a), escape(b), amps, width, width / 10, width / 10, width))
    out.append('iprobe_options options save=selected currents=selected pwr=none subcktprobelvl=0')
    prefix = dut.prefix + '.' if dut.prefix else ''
    if dut.prefix:
        out.append('save %s:currents' % escape(dut.prefix))
    if save_voltages:
        for net in sorted(set(dut.flat)):
            if net != '0':
                out.append('save %s' % escape(net))
    for device in dut.devices:
        name = escape(prefix + device.path.replace('/', '.'))
        if len(device.nets) == 2 and device.master not in PRIMITIVE_TERMINALS:
            out.append('save %s:1 %s:2' % (name, name))  # ":currents" gives one side of a two-terminal device
        else:
            out.append('save %s:currents' % name)
    out.append('iprobe_subckts info what=subckts where=file file="subckts.txt"')
    out.append('iprobe_nodes info what=nodes where=file file="nodes.txt"')
    params = ' '.join('%s=%s' % kv for kv in sorted(tran.params.items()))
    out.append('iprobe_tran tran stop=%.10g outputstart=%.10g %s annotate=status'
               % (tran.stop, tran.output_start, params))
    path = os.path.join(folder, 'deck.scs')
    with open(path, 'w') as fh:
        fh.write('\n'.join(out) + '\n')
    return path
