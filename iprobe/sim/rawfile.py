"""Read simulator results without a graphical environment: Nutmeg raw files (binary, ASCII) and PSF ASCII."""
from __future__ import print_function

import os
import re

import numpy as np


class ResultError(Exception):
    pass


class Transient(object):
    """`names` without the time axis; `values` is points x signals (possibly a memory map)."""

    def __init__(self, time, names, values, title=''):
        self.time, self.names, self.values, self.title = time, names, values, title


def _read_nutmeg(path):
    """The last transient plot of a raw file."""
    size = os.path.getsize(path)
    found = None
    with open(path, 'rb') as fh:
        while True:
            head, variables, section, listing = {}, [], None, False
            while section is None:
                line = fh.readline()
                if not line:
                    break
                text = line.decode('latin-1').strip()
                low = text.lower()
                if low in ('binary:', 'values:'):
                    section = low[:-1]
                    break
                if low.startswith('variables:'):
                    listing, text = True, text.split(':', 1)[1].strip()
                if listing:
                    if text:
                        variables.append(text.split()[1])
                elif ':' in text:
                    key, value = text.split(':', 1)
                    head[key.strip().lower()] = value.strip()
            if section is None:
                break
            try:
                nvar, npoint = int(head['no. variables']), int(head['no. points'])
            except (KeyError, ValueError):
                raise ResultError('%s: the raw file header has no variable or point count' % os.path.basename(path))
            if len(variables) != nvar:
                raise ResultError('%s: %d variables announced, %d listed' % (os.path.basename(path), nvar,
                                                                            len(variables)))
            is_complex = 'complex' in head.get('flags', '').lower()
            tran = variables[:1] == ['time']
            if section == 'binary':
                start = fh.tell()
                count = nvar * npoint * (2 if is_complex else 1)
                if start + 8 * count > size:
                    raise ResultError('%s is shorter than its header says: the simulation did not finish writing'
                                      % os.path.basename(path))
                if tran and not is_complex and npoint > 0:
                    found = (variables, start, nvar, npoint, None)
                fh.seek(start + 8 * count)
            else:
                values = []
                need = nvar * npoint
                while len(values) < need:
                    line = fh.readline()
                    if not line:
                        raise ResultError('%s ends inside the values' % os.path.basename(path))
                    words = line.decode('latin-1').split()
                    if len(values) % nvar == 0 and len(words) > 1:
                        words = words[1:]              # the point number
                    values.extend(words)
                if tran and not is_complex:
                    found = (variables, None, nvar, npoint,
                             np.array(values, dtype=float).reshape(npoint, nvar))
    if found is None:
        raise ResultError('%s holds no transient result' % os.path.basename(path))
    names, start, nvar, npoint, data = found
    if data is None:
        for order in ('<f8', '>f8'):                   # the byte order is the one that gives a rising time axis
            data = np.memmap(path, dtype=order, mode='r', offset=start, shape=(npoint, nvar))
            time = np.array(data[:, 0], dtype=float)
            with np.errstate(invalid='ignore', over='ignore'):
                good = np.all(np.isfinite(time)) and np.all(np.diff(time) >= 0) and \
                    (npoint < 2 or 1e-24 < time[-1] < 1e6)
            if good:
                break
        else:
            raise ResultError('%s: the time axis is not increasing' % os.path.basename(path))
    return Transient(np.array(data[:, 0], dtype=float), names[1:], data[:, 1:], os.path.basename(path))


def _read_psfascii(path):
    with open(path, 'r', errors='replace') as fh:
        text = fh.read()
    parts = re.split(r'(?m)^VALUE\s*$', text, 1)
    if len(parts) != 2:
        raise ResultError('%s holds no values' % os.path.basename(path))
    trace = re.split(r'(?m)^TRACE\s*$', parts[0], 1)[-1]
    listed = re.findall(r'(?m)^"((?:[^"\\]|\\.)+)"\s+"', trace)
    pairs = re.findall(r'(?m)^"((?:[^"\\]|\\.)+)"\s+([-+0-9.eE]+)\s*$', parts[1])
    if not pairs or pairs[0][0] != 'time':
        raise ResultError('%s is not a transient result' % os.path.basename(path))
    names = []
    for name, _ in pairs[1:]:
        if name == 'time':
            break
        names.append(name)
    width = len(names) + 1
    if len(pairs) % width or listed and len(names) > len(listed):
        raise ResultError('%s: the points do not all carry the same signals' % os.path.basename(path))
    data = np.array([p[1] for p in pairs], dtype=float).reshape(-1, width)
    return Transient(data[:, 0], [n.replace('\\', '') for n in names], data[:, 1:], os.path.basename(path))


def read_transient(path):
    """A transient result from a raw file, a PSF ASCII file, or a directory that holds one."""
    if os.path.isdir(path):
        for folder, _, files in os.walk(path):
            for name in sorted(files):
                if re.search(r'\.tran(\.tran)?$|\.raw$', name):
                    return read_transient(os.path.join(folder, name))
        raise ResultError('no transient result below %s' % path)
    if not os.path.isfile(path):
        raise ResultError('there is no result file %s' % path)
    with open(path, 'rb') as fh:
        head = fh.read(64)
    if head.lstrip().startswith(b'HEADER'):
        return _read_psfascii(path)
    if head.lower().startswith((b'title:', b'plotname:')):
        return _read_nutmeg(path)
    raise ResultError('%s: unknown result format. Use a Nutmeg raw file (spectre -format nutbin) or PSF ASCII '
                      '(-format psfascii)' % os.path.basename(path))


def read_subckts(path):
    """`info what=subckts`: {subcircuit: [terminals]}; terminals include the implicit global ones."""
    out = {}
    if not path or not os.path.isfile(path):
        return out
    with open(path, 'r', errors='replace') as fh:
        text = fh.read()
    for block in re.split(r'(?m)^Sub-Circuit:\s*', text)[1:]:
        name = block.split('\n', 1)[0].strip()
        m = re.search(r'(?ms)^Subckt Terminals:(.*?)^Subckt Instances:', block)
        if m:
            out[name] = m.group(1).split()
    return out


def read_nodes(path):
    """`info what=nodes`: {primitive instance: (primitive, [(terminal, flat node)])}."""
    out = {}
    if not path or not os.path.isfile(path):
        return out
    current = None
    with open(path, 'r', errors='replace') as fh:
        for line in fh:
            m = re.match(r'^(\w[\w$]*): (\S+)(?: of \S+)?\s*$', line)
            if m:
                current = out[m.group(2)] = (m.group(1), [])
                continue
            m = re.match(r'^\s+(\S+) : (\S+)\s*$', line)
            if m and current is not None:
                current[1].append((m.group(1), m.group(2)))
    return out
