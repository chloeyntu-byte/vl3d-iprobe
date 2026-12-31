"""From the parsed netlist to the list of device instances below the DUT, with their nets.

A *device* is the level that exists as one instance in the layout: a simulator primitive, a compact
model instance, or a process subcircuit (RF transistor, MIM or MOM capacitor, poly resistor …). A
subcircuit of the design itself is hierarchy and is entered.
"""
from __future__ import print_function

import fnmatch

from .netlist import NetlistError, evaluate


class Device(object):
    """One device instance; `nets` and `flat` run parallel to the instance's nodes."""
    __slots__ = ('path', 'master', 'nets', 'flat', 'multiplier', 'primitive', 'conditional')

    def __init__(self, path, master, nets, flat, multiplier, primitive, conditional):
        self.path, self.master, self.nets, self.flat = path, master, nets, flat
        self.multiplier, self.primitive, self.conditional = multiplier, primitive, conditional


class Dut(object):
    def __init__(self, instance, cell, ports, nets, flat):
        self.instance, self.cell = instance, cell      # instance: path in the testbench, '/'-separated
        self.ports, self.nets, self.flat = ports, nets, flat
        self.devices = []
        self.prefix = instance.replace('/', '.')
        self.tied = {}                                 # testbench net -> DUT pins tied to it outside


def _match(name, patterns):
    return any(fnmatch.fnmatchcase(name, p) for p in patterns or ())


class Hierarchy(object):
    def __init__(self, design, device_cells=(), hierarchy_cells=(), max_devices=200000):
        self.design = design
        self.device_cells = list(device_cells or ())
        self.hierarchy_cells = list(hierarchy_cells or ())
        self.max_devices = max_devices

    def definition(self, scope, inst):
        """The design subcircuit an instance enters, or None when it is a device."""
        sub = scope.lookup(inst.master)
        if sub is None or _match(inst.master, self.device_cells):
            return None
        if sub.inline and not _match(inst.master, self.hierarchy_cells):
            return None
        return sub

    def candidates(self):
        """Top-level instances that can be the DUT, largest first: [(name, cell, number of devices)]."""
        memo = {}

        def count(sub, seen):
            if sub in memo:
                return memo[sub]
            if sub in seen:
                raise NetlistError('subcircuit %s contains itself' % sub.name)
            total = 0
            for inst in sub.instances:
                inner = self.definition(sub, inst)
                total += 1 if inner is None else count(inner, seen | {sub})
            memo[sub] = total
            return total

        rows = []
        for inst in self.design.top.instances:
            sub = self.definition(self.design.top, inst)
            if sub is not None:
                rows.append((inst.name, inst.master, count(sub, frozenset())))
        return sorted(rows, key=lambda r: -r[2])

    def choose_dut(self, name=None, layout_cell=None):
        """The DUT's instance path. Without a name: the instance of the layout's top cell, the only candidate, or one
        clearly larger than the rest."""
        if name:
            return name.strip('/').replace('\\', '')
        rows = self.candidates()
        if layout_cell:
            found = self.find_cell(layout_cell)
            if len(found) > 1:
                raise NetlistError('the testbench has several instances of %s, choose one with --dut: %s'
                                   % (layout_cell, ', '.join(found[:12])))
            if found:
                return found[0]
        if not rows:
            raise NetlistError('no DUT found: the testbench has no instance of a design subcircuit. '
                               'Give --dut, or --dut . when the whole netlist is the circuit')
        if len(rows) > 1 and rows[0][2] < 3 * max(1, rows[1][2]):
            raise NetlistError('several instances can be the DUT, choose one with --dut: '
                               + ', '.join('%s (%s, %d devices)' % r for r in rows[:12]))
        return rows[0][0]

    def find_cell(self, cell):
        """Instance paths of the outermost level that holds `cell` (the top cell of a layout).

        A suffix after the name is accepted (`CORE__2`, `CORE_sim`): netlisters and annotation tools rename copies."""
        want = cell.strip().lower()

        def rank(name):
            name = name.lower()
            if name == want:
                return 0
            return 1 if name.startswith(want) and not name[len(want)].isalnum() else None

        level = [('', self.design.top)]
        for _ in range(32):
            hits, below = [], []
            for prefix, scope in level:
                for inst in scope.instances:
                    sub = self.definition(scope, inst)
                    if sub is None:
                        continue
                    if rank(inst.master) is not None:
                        hits.append((rank(inst.master), prefix + inst.name))
                    elif len(below) < 20000:
                        below.append((prefix + inst.name + '/', sub))
            if hits:
                best = min(hits)[0]
                return [path for r, path in hits if r == best]
            level = below
            if not level:
                break
        return []

    # ---- flatten ------------------------------------------------------------------------------------
    def _walk_to(self, path):
        """(scope, instance, environment, multiplier, flat nets by name) at a testbench path."""
        scope = self.design.top
        env = dict(scope.params)
        multiplier = 1.0
        flat = None
        inst = None
        prefix = ''
        for part in path.split('/'):
            inst = next((i for i in scope.instances if i.name == part), None)
            if inst is None:
                near = [i.name for i in scope.instances if self.definition(scope, i) is not None][:12]
                raise NetlistError('there is no instance "%s" in %s; subcircuit instances there: %s'
                                   % (part, scope.name or 'the testbench', ', '.join(near) or 'none'))
            sub = self.definition(scope, inst)
            if sub is None:
                raise NetlistError('"%s" is a device (%s), not a circuit with devices inside' % (part, inst.master))
            nets = [self._flat(n, prefix, flat) for n in inst.nodes]
            env, m = self._environment(sub, inst, env)
            multiplier = None if m is None or multiplier is None else multiplier * m
            flat = dict(zip(sub.ports, nets))
            prefix = prefix + part + '.'
            scope = sub
        return scope, inst, env, multiplier, flat, prefix

    def _flat(self, net, prefix, ports):
        if ports is not None and net in ports:
            return ports[net]
        return net if ports is None or self.design.is_global(net) else prefix + net

    def _environment(self, sub, inst, env):
        inner = dict(self.design.top.params)
        inner.update(sub.params)
        for key, value in inst.params.items():
            number = evaluate(value, env)
            inner[key] = value if number is None else repr(number)
        if 'm' in inst.params:
            return inner, evaluate(inst.params['m'], env)
        return inner, 1.0

    def dut(self, name=None, layout_cell=None):
        """Flatten the DUT. `name` '.' takes the whole netlist (no pins, sources included)."""
        path = '' if name == '.' else self.choose_dut(name, layout_cell)
        if path == '':
            scope, env, multiplier, flat, prefix = self.design.top, dict(self.design.top.params), 1.0, None, ''
            result = Dut('', '', [], [], [])
        else:
            scope, inst, env, multiplier, flat, prefix = self._walk_to(path)
            if len(inst.nodes) != len(scope.ports):
                raise NetlistError('%s has %d nodes but %s has %d pins'
                                   % (path, len(inst.nodes), scope.name, len(scope.ports)))
            nets = list(scope.ports)
            result = Dut(path, scope.name, list(scope.ports), nets, [flat[p] for p in scope.ports])
            for pin, net in zip(scope.ports, result.flat):
                result.tied.setdefault(net, []).append(pin)
        local = None if flat is None else dict((p, p) for p in scope.ports)
        self._enter(result, scope, env, multiplier, flat, prefix, local, '')
        if not result.devices:
            raise NetlistError('no devices below %s' % (path or 'the top level'))
        return result

    def _enter(self, result, scope, env, multiplier, flat, prefix, local, path, seen=()):
        if scope in seen:
            raise NetlistError('subcircuit %s contains itself' % scope.name)
        done = set()
        for inst in scope.instances:
            if inst.name in done:                      # the other branch of an if/else
                continue
            done.add(inst.name)
            flats = [self._flat(n, prefix, flat) for n in inst.nodes]
            nets = []
            for n in inst.nodes:
                if local is not None and n in local:
                    nets.append(local[n])
                else:
                    nets.append(n if self.design.is_global(n) else path + n)
            sub = self.definition(scope, inst)
            if sub is None:
                m = evaluate(inst.params.get('m', '1'), env)
                total = None if m is None or multiplier is None else m * multiplier
                result.devices.append(Device(path + inst.name, inst.master, nets, flats, total,
                                             None, inst.conditional))
                if len(result.devices) > self.max_devices:
                    raise NetlistError('more than %d devices below the DUT; raise --max-devices to go on'
                                       % self.max_devices)
                continue
            if len(sub.ports) != len(inst.nodes):
                raise NetlistError('%s%s has %d nodes but %s has %d pins'
                                   % (path, inst.name, len(inst.nodes), sub.name, len(sub.ports)))
            inner, m = self._environment(sub, inst, env)
            total = None if m is None or multiplier is None else m * multiplier
            self._enter(result, sub, inner, total, dict(zip(sub.ports, flats)), prefix + inst.name + '.',
                        dict(zip(sub.ports, nets)), path + inst.name + '/', seen + (scope,))
