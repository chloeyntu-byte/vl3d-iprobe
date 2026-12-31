"""Current-density limits per layer: request > technology file > generic estimate.

The estimate is NOT the rules of any process. It follows from the material, the layer's own thickness and its height
above the substrate, with self-heating as the main effect (model and sources: docs/IPROBE.md, "Limits"). The viewer's
Technology window does the same arithmetic; tests/data/limit_estimates.json holds the numbers both sides have to give.
"""
from __future__ import division

import math
import re

METRICS = ('avg', 'rms', 'peak')
J_KEYS = {'avg': 'jAvgMaPerUm2', 'rms': 'jRmsMaPerUm2', 'peak': 'jPeakMaPerUm2'}
I_KEYS = {'avg': 'iAvgMaPerCut', 'rms': 'iRmsMaPerCut', 'peak': 'iPeakMaPerCut'}
PLACEHOLDER_NOTE = 'generic estimate from material, thickness and self-heating, not a process rule'
THICK_THRESHOLD_UM = 1.0
ALUMINIUM_BELOW = 3.8e7                  # S/m; aluminium is about 3.5e7, but so are thin copper lines
NO_SIZE_EFFECT_UM = 0.25                 # metal from this thickness on conducts like its bulk

ASSUMPTIONS = {
    'temperatureRiseK': 10.0,            # allowed self-heating
    'operatingTemperatureC': 105.0,      # of the chip, before self-heating
    'dielectricWPerMK': 1.1,             # thermal conductivity of the oxide around the wires; low-k: 0.2 to 0.6
    'referenceWidthUm': 10.0,            # rms limits are those of a line this wide; narrower lines run cooler
    'pulseNs': 100.0,                    # a single current pulse that heats the metal before any heat leaves it
}
# bulk conductivity at 20 C (S/m), its temperature coefficient (1/K), average limit for electromigration (mA/um2,
# order of magnitude of MIL-PRF-38535F, A.3.5.5), heat capacity (J/(m3 K))
METALS = {
    'Cu': (5.8e7, 0.0039, 10.0, 3.45e6),
    'Al': (3.5e7, 0.0039, 5.0, 2.43e6),
    'Au': (4.1e7, 0.0034, 6.0, 2.49e6),
    'W': (1.8e7, 0.0045, 5.0, 2.55e6),
}
MATERIAL_NAMES = {'cu': 'Cu', 'copper': 'Cu', 'al': 'Al', 'alcu': 'Al', 'aluminium': 'Al', 'aluminum': 'Al', 'au': 'Au',
                  'gold': 'Au', 'w': 'W', 'tungsten': 'W', 'poly': 'poly', 'polysilicon': 'poly'}
HEAT_SPREAD = 0.88                       # Bilotti 1974: the heat of a line w wide leaves over w + 0.88 h
MIN_HEIGHT_UM = 0.1
CUT_RESISTIVITY = 3.0                    # a filled cut with its liner and interfaces, relative to the bulk metal
CUT_COVERAGE = 0.25                      # share of a cut array that is cut


def _num(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def assumptions_of(*docs):
    """The assumptions of the estimate; later documents (``vl3d.tech.v1``: ``assumptions``) win."""
    out = dict(ASSUMPTIONS)
    for doc in docs:
        given = doc.get('assumptions') if isinstance(doc, dict) else None
        if isinstance(given, dict):                          # other formats keep a list of names there
            out.update((k, _num(given[k])) for k in ASSUMPTIONS if _num(given.get(k)))
    return out


def estimate(material, thickness_um, height_um, cut=False, metal='Cu', assumptions=None):
    """Limits in mA/um2 of cross-section, ``{avg, rms, peak}``; only ``avg`` without a thickness and a height.

    ``cut``: a via or contact filled with ``material``, ``thickness_um`` tall, under or over ``metal``, which gives the
    average limit."""
    a = assumptions or ASSUMPTIONS
    source = metal if cut else material
    if source not in METALS:
        return {}
    out = {'avg': METALS[source][2]}
    if material not in METALS or height_um is None or not _num(thickness_um):
        return out
    sigma, alpha, _, heat = METALS[material]
    hot = a['operatingTemperatureC'] + a['temperatureRiseK']
    rho = (1.0 / sigma) * (1.0 + alpha * (hot - 20.0)) * (CUT_RESISTIVITY if cut else 1.0)
    heated = thickness_um * (CUT_COVERAGE if cut else 1.0)
    path = 1.0 / max(MIN_HEIGHT_UM, height_um) + HEAT_SPREAD / a['referenceWidthUm']
    rms = math.sqrt(a['temperatureRiseK'] * a['dielectricWPerMK'] * path / (rho * heated)) * 1e-3
    pulse = math.sqrt(heat * a['temperatureRiseK'] / (rho * a['pulseNs'] * 1e-9)) * 1e-9
    out['rms'] = float('%.3g' % rms)
    out['peak'] = float('%.3g' % max(pulse, rms))            # what may flow for ever may flow for a pulse
    return out


def _aluminium_name(name):
    """Pads and redistribution: AL..., AP..., ...RDL..."""
    words = re.split('[^A-Z0-9]+', str(name).upper())
    return any(w.startswith(('AL', 'AP')) or 'RDL' in w for w in words)


def _tech_conductivity(layer):
    """What the technology says (S/m), for wide lines where it knows them; ``None`` when it says nothing."""
    if 'conductivity' in layer.assumed:
        return None
    known = [layer.sigma]
    if layer.rs and layer.thickness and not layer.sigma:
        known.append(1.0 / (layer.rs * layer.thickness * 1e-6))
    if layer.rho_table:
        known.append(1e6 / min(rho for _, rho in layer.rho_table))
    return max(v or 0.0 for v in known) or None


def _guess_stack_metal(tech, own):
    """Metal of the layers without a material, judged together: a thin copper line conducts no better than aluminium.

    Copper unless every conductivity the technology gives for them is one of aluminium, on at least one metal too thick
    for that size effect. Edits do not count, so changing one layer never changes the guess for another."""
    known = []
    for layer in tech.layers.values():
        if layer.kind != 'metal' or _aluminium_name(layer.name):
            continue
        names = [layer.name] + [a for a, c in tech.aliases.items() if c == layer.name]
        declared = [m for m in (MATERIAL_NAMES.get(str(own.get(n.upper(), {}).get('material')).strip().lower()) for n in names) if m]
        if 'Cu' in declared:
            return 'Cu'
        sigma = _tech_conductivity(layer)
        if sigma and not declared:
            known.append((sigma, layer.thickness or 0.0))
    low = all(sigma < ALUMINIUM_BELOW for sigma, _ in known)
    return 'Al' if low and any(t >= NO_SIZE_EFFECT_UM for _, t in known) else 'Cu'


def _metal_beside(layer, metals):
    """The metal above a cut (preferred) or below it; ``metals``: layers from bottom to top."""
    for names in (layer.upper, None, layer.lower):
        for m in metals:
            if (m.name in names) if names is not None else (None not in (m.zb, layer.zt) and m.zb >= layer.zt - 1e-3):
                return m
    return metals[-1] if metals else None


def _rows(tech):
    """``{LAYER: row}`` of a vl3d.tech.v1 document, a technology file or a layer profile."""
    out = {}
    if not isinstance(tech, dict):
        return out
    rows = list(tech.get('layers') or [])
    rows += [r for r in (tech.get('streamLayers') or {}).values() if isinstance(r, dict)]
    for row in rows:
        if isinstance(row, dict) and row.get('name'):
            merged = dict(row.get('electrical') or {}) if isinstance(row.get('electrical'), dict) else {}
            merged.update(row)
            out.setdefault(str(row['name']).strip().upper(), {}).update(merged)
    return out


def request_thickness(rows, names):
    """The thickness a client asks to judge a layer with (edited in its technology table), or ``None``. One that is
    only the height a layer is drawn with does not count."""
    for row in (rows[n] for n in names if n in rows):
        src = row.get('sources')
        if row.get('thicknessUm') and not row.get('approximate') \
                and not (isinstance(src, dict) and src.get('thicknessUm') == 'assumed'):
            return row['thicknessUm']
    return None


def layer_table(ix, tech_doc=None, session_tech=None, use_defaults=True):
    """Per analysed layer: thickness, class, material, limits and where each of them comes from.

    ``limits`` maps metric -> mA/um2 for conductors and metric -> mA per cut (``perCutArea`` metric -> mA/um2
    of cut area when only the estimate is known) for cuts. A metric without a limit is left out: it gets
    densities but no ratio."""
    request, own = _rows(tech_doc), _rows(session_tech)
    threshold = _num((tech_doc or {}).get('thickThresholdUm')) or _num((session_tech or {}).get('thickThresholdUm')) \
        or THICK_THRESHOLD_UM
    assumed = assumptions_of(session_tech, tech_doc)
    substrate = (tech_doc or {}).get('substrate')
    edited_top = (substrate.get('zTopUm') if isinstance(substrate, dict) else None) or 0.0
    stack_metal = _guess_stack_metal(ix.tech, own)
    table, pending = {}, []

    def estimated(layer, out, **cut):
        """Heights are those of the request where it brings its own (thickness edits move the layers above)."""
        own_z = next((request[n]['zBottomUm'] for n in out['names'] if request.get(n, {}).get('zBottomUm') is not None), None)
        height = own_z - edited_top if own_z is not None else None if layer.zb is None else layer.zb - ix.tech.substrate_top()
        return estimate(out['material'], out['thicknessUm'], height, assumptions=assumed, **cut)

    for layer in ix.layers:
        names = [n.upper() for n in [layer.name] + [a for a, c in ix.tech.aliases.items() if c == layer.name]]
        row = {}
        for src in (own, request):
            for n in names:
                if n in src:
                    row.update(dict((k, v) for k, v in src[n].items() if v is not None and k != 'limits'))
        t = _num(request_thickness(request, names)) or layer.thickness
        out = {'name': layer.name, 'conductor': bool(layer.is_conductor), 'kind': layer.kind, 'thicknessUm': t, 'names': names}
        mat = MATERIAL_NAMES.get(str(row.get('material')).strip().lower())
        if mat:
            out['material'], out['materialSource'] = mat, row.get('materialSource') or 'profile'
        elif layer.kind == 'metal':
            out['material'] = 'Al' if _aluminium_name(layer.name) else stack_metal
            out['materialSource'] = 'assumed'
        elif layer.is_cut:
            out['material'], out['materialSource'] = None, 'assumed'     # with the metal beside it, below
        else:
            out['material'], out['materialSource'] = None, 'assumed'
        if layer.kind == 'metal':
            cls = row.get('thickClass')
            out['thickClass'] = cls if cls in ('thick', 'thin') else ('thick' if t and t >= threshold else 'thin')
        limits, source = {}, None
        keys = J_KEYS if layer.is_conductor else I_KEYS
        for src, label in ((own, 'profile'), (request, 'user')):
            for n in names:
                lim = src.get(n, {}).get('limits')
                if not isinstance(lim, dict):
                    continue
                got = dict((m, _num(lim.get(keys[m]))) for m in METRICS if _num(lim.get(keys[m])))
                if got:
                    limits.update(got)
                    source = src[n].get('limitsSource') or label
        explicit_none = any(isinstance(src.get(n, {}).get('limits'), dict) for src in (own, request) for n in names)
        if not limits:                                       # the older single number per layer
            old = _num(row.get('jMaxMaPerUm') if layer.is_conductor else row.get('iMaxMaPerCut'))
            if old and (not layer.is_conductor or t):
                limits['avg'] = old / t if layer.is_conductor else old
                source = 'profile'
        if not limits and use_defaults and not explicit_none:
            if layer.kind == 'metal':
                limits = estimated(layer, out)
                source = 'default' if limits else None
            elif layer.is_cut:
                pending.append(layer)
        out['limits'], out['limitsSource'] = limits, source or 'none'
        table[layer.name] = out
    metals = sorted((l for l in ix.layers if l.kind == 'metal'), key=lambda l: (l.zb is None, l.zb or 0.0))
    for layer in ix.layers:                                  # the metal beside a cut decides, whatever its order in the list
        if not layer.is_cut:
            continue
        out, beside = table[layer.name], _metal_beside(layer, metals)
        metal = table[beside.name]['material'] if beside else 'Cu'
        if out['material'] is None:
            out['material'] = 'W' if layer.kind == 'contact' or metal != 'Cu' else 'Cu'
        if layer in pending:
            density = estimated(layer, out, cut=True, metal=metal)
            if density:
                out['perCutArea'], out['limitsSource'] = density, 'default'
    for out in table.values():
        del out['names']
    return table


def describe(table):
    """The table as sent to a client (one row per layer)."""
    rows = []
    for name, r in table.items():
        row = dict((k, r[k]) for k in ('name', 'kind', 'thicknessUm', 'material', 'materialSource', 'limitsSource')
                   if k in r)
        if 'thickClass' in r:
            row['thickClass'] = r['thickClass']
        keys = J_KEYS if r['conductor'] else I_KEYS
        row['limits'] = dict((keys[m], v) for m, v in r['limits'].items())
        if r.get('perCutArea'):
            row['limitsPerCutArea'] = dict((J_KEYS[m], v) for m, v in r['perCutArea'].items())
        if r['limitsSource'] == 'default':
            row['note'] = PLACEHOLDER_NOTE
        rows.append(row)
    return rows
