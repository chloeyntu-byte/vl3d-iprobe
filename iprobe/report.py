"""Self-contained HTML reliability report (no external resources, no script)."""
from __future__ import division

from . import limits as limmod
from .overview import places

try:
    from html import escape
except ImportError:  # pragma: no cover
    from cgi import escape

CSS = """
:root{color-scheme:light dark;--bg:#fbfbfa;--fg:#1c1f23;--mut:#667;--line:#d9dbdf;--bad:#b3261e;--warn:#a15c00;--ok:#2c6e49;--bar:#c9d3e3}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--fg:#e6e7ea;--mut:#9aa0aa;--line:#33373d;--bad:#ff8a80;--warn:#ffb95c;--ok:#7bd3a1;--bar:#33425c}}
body{margin:0 auto;max-width:1180px;padding:28px 20px 60px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,Segoe UI,Helvetica,Arial,sans-serif}
h1{font-size:22px;margin:0 0 2px}h2{font-size:16px;margin:30px 0 8px}p{margin:6px 0}.mut{color:var(--mut)}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{padding:4px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{font-weight:600;color:var(--mut);position:sticky;top:0;background:var(--bg)}td.l,th.l{text-align:left}td.t{white-space:normal;min-width:150px}.wrap{overflow-x:auto}
.kpi{display:flex;flex-wrap:wrap;gap:10px 34px;margin:16px 0}.kpi div b{display:block;font-size:22px;font-weight:600}
.bad{color:var(--bad);font-weight:600}.warn{color:var(--warn)}.ok{color:var(--ok)}.note{border-left:3px solid var(--warn);padding:6px 12px;margin:12px 0}
@media print{th{position:static}}
"""


PEAK_MISSED = 0.1          # share of a peak the samples may miss before it is said


def _n(v, digits=3):
    if v is None:
        return '&ndash;'
    if isinstance(v, str):
        return escape(v)
    return ('%.' + str(digits) + 'g') % v


def _ratio(v):
    if v is None:
        return '<td>&ndash;</td>'
    cls = 'bad' if v > 1.0 else 'warn' if v > 0.8 else ''
    return '<td class="%s">%s</td>' % (cls, _share(v))


def _share(v):
    """0.7208 -> 72 %, 42.16 -> 42.2x, as in the viewer's panel."""
    if v is None:
        return '&ndash;'
    if v >= 9.995:
        return ('%.3g' % v if v < 1000 else '%.0f' % v) + '&times;'
    return '%.1f %%' % (100 * v) if v < 0.0995 else '%.0f %%' % (100 * v)


def _count(n, noun):
    return '%d %s%s' % (n, noun, '' if n == 1 else 's')


def _table(head, rows):
    h = ''.join('<th class="%s">%s</th>' % ('l' if left else '', escape(t)) for t, left in head)
    return '<div class="wrap"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>' % (
        h, ''.join('<tr>%s</tr>' % r for r in rows))


def _l(text):
    return '<td class="l">%s</td>' % escape(str(text))


def _td(v, digits=3):
    return '<td>%s</td>' % _n(v, digits)


def html_report(doc, max_nets=500):
    from .reliability import basis_text
    s = doc['summary']
    cov = doc['coverage']
    placeholder = any(r['limitsSource'] == 'default' for r in doc['limits'])
    win = doc['waveforms'].get('window') or {}
    t = doc['waveforms']['time']
    span = (t['t1S'] - t['t0S']) * 1e9
    out = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Current density report - %s</title>'
           '<meta name="viewport" content="width=device-width,initial-scale=1"><style>%s</style></head><body>'
           % (escape(doc.get('cell') or 'layout'), CSS)]
    out.append('<h1>Current density report</h1><p class="mut">%s &middot; %.4g ns of simulated currents%s</p>'
               % (escape(doc.get('cell') or 'layout'), span,
                  ', f0 %.4g GHz' % (win['f0Hz'] / 1e9) if win.get('f0Hz') else ''))
    out.append('<div class="kpi"><div><b class="%s">%s</b>nets over a limit</div><div><b>%s</b>worst share of a limit</div>'
               '<div><b>%d</b>nets analysed</div><div><b>%.1f %%</b>of the simulated current placed</div></div>'
               % ('bad' if s['overLimit'] else 'ok' if s['worstRatio'] is not None else '',
                  s['overLimit'] if s['worstRatio'] is not None else '&ndash;', _share(s['worstRatio']), s['done'],
                  100 * cov['currentRmsFraction']))
    text = basis_text(doc['basis'])
    out.append('<p class="mut">%s.</p>' % escape(text[0].upper() + text[1:]))
    if s['worstRatio'] is None:
        out.append('<p class="note">No net could be judged: no simulated current was placed on metal with a limit.</p>')
    peaks = doc['waveforms'].get('peaks') or {}
    if peaks.get('missed', 0) >= PEAK_MISSED:
        out.append('<p class="note">Peaks are those of the samples, one every %.3g ps. The simulator saw up to %.0f %% more at %s. '
                   'Simulate with more samples to judge peaks.</p>' % (t['dtS'] * 1e12, 100 * peaks['missed'] / (1 - peaks['missed']) if peaks['missed'] < 0.99 else 999,
                                                                          _count(peaks['rows'], 'terminal')))
    if placeholder:
        out.append('<p class="note">Limits marked &ldquo;default&rdquo; are estimated from material, thickness and '
                   'self-heating, not the rules of a process. Enter the limits of your PDK before sign-off.</p>')
    out.append('<h2>Most loaded places</h2><p class="mut">Segments and cut arrays of one net within 2 um of a more loaded '
               'one are counted there, for example a stack of vias.</p>')
    rows = []
    for v in places(doc['violations'])[:60]:
        where = '%.2f, %.2f' % (v['at']['x'], v['at']['y'])
        if v['type'] == 'via':
            body = _l(_count(v['cuts'], 'cut')) + _td(v['perCutMa']) + _td(v['limitMaPerCut']) + _l('mA / cut')
        else:
            body = _l('%.3g um wide' % v['widthUm']) + _td(v['jMaPerUm2']) + _td(v['limitMaPerUm2']) + _l('mA / um2')
        more = [_count(v['segments'] - (v['type'] != 'via'), 'segment') if v['segments'] - (v['type'] != 'via') else '',
                _count(v['arrays'] - (v['type'] == 'via'), 'cut array') if v['arrays'] - (v['type'] == 'via') else '']
        more = ' and '.join(t for t in more if t)
        others = [n for n in v['layers'] if n != v['layer']]
        if more and others:
            more += ' on ' + ', '.join(others[:6])
        rows.append(_l(v['net']) + _l(v['layer']) + _ratio(v['ratio']) + _l(v['metric']) + body
                    + _td(v['currentA'] * 1e3) + _l(where) + '<td class="l t">%s</td>' % escape(more))
    out.append(_table([('Net', 1), ('Layer', 1), ('Of limit', 0), ('Metric', 1), ('What', 1), ('Value', 0), ('Limit', 0),
                       ('Unit', 1), ('Current mA', 0), ('At um', 1), ('With it', 1)], rows) if rows else '<p>No limit is known.</p>')
    out.append('<h2>Nets</h2>')
    rows = []
    for r in doc['nets'][:max_nets]:
        w = r.get('worst') or {}
        cells = _l(r['net']) + _ratio(r.get('worstRatio'))
        for m in limmod.METRICS:
            cells += _ratio((w.get(m) or {}).get('ratio'))
        best = w.get(r.get('worstMetric')) or {}
        cells += _l(best.get('layer', '')) + ''.join(
            _td(None if not r.get('maxA') else r['maxA'][m] * 1e3) for m in limmod.METRICS)
        cells += _td(r.get('over')) + _td(None if r.get('imbalance') is None else 100 * r['imbalance'], 2)
        rows.append(cells)
    out.append(_table([('Net', 1), ('Worst', 0), ('avg / limit', 0), ('rms / limit', 0), ('peak / limit', 0), ('Layer', 1), ('I avg mA', 0),
                       ('I rms mA', 0), ('I peak mA', 0), ('Over', 0), ('Imbalance %', 0)], rows))
    if len(doc['nets']) > max_nets:
        out.append('<p class="mut">%d more nets are in the CSV and JSON exports.</p>' % (len(doc['nets']) - max_nets))
    out.append('<h2>Limits used</h2>')
    rows = []
    for r in doc['limits']:
        lim = r.get('limits') or {}
        if r['kind'] not in ('metal', 'via', 'contact'):
            continue
        keys = limmod.J_KEYS if r['kind'] == 'metal' else limmod.I_KEYS
        area = r.get('limitsPerCutArea')
        vals = [area[limmod.J_KEYS[m]] for m in limmod.METRICS] if area else [lim.get(keys[m]) for m in limmod.METRICS]
        unit = 'mA / um2' if r['kind'] == 'metal' else 'mA / um2 of cut' if area else 'mA / cut'
        rows.append(_l(r['name']) + _l(r.get('thickClass') or r['kind']) + _l(r.get('material') or '')
                    + _td(r.get('thicknessUm')) + ''.join(_td(v) for v in vals) + _l(unit) + _l(r['limitsSource']))
    out.append(_table([('Layer', 1), ('Class', 1), ('Material', 1), ('Thickness um', 0), ('avg', 0), ('rms', 0),
                       ('peak', 0), ('Unit', 1), ('Source', 1)], rows))
    miss = doc['unmatched']
    out.append('<h2>Coverage</h2><p>%d of %d schematic devices and %d of %d nets have a place in the layout.</p>'
               % (cov['instancesMatched'], cov['instances'], cov['netsMatched'], cov['nets']))
    if miss['schematic'] or miss['terminals']:
        rows = [_l(r['instance']) + _td(r['rmsA'] * 1e3) + _l(r['reason']) for r in miss['schematic'][:40]]
        rows += [_l('%s : %s' % (r['instance'], r['net'])) + _td(r['rmsA'] * 1e3) + _l(r['reason'])
                 for r in miss['terminals'][:40]]
        out.append(_table([('Not placed', 1), ('I rms mA', 0), ('Reason', 1)], rows))
    out.append('<h2>Method</h2><ul>%s</ul>' % ''.join('<li>%s</li>' % escape(a) for a in doc['approximations']))
    out.append('</body></html>')
    return ''.join(out)
