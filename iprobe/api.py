"""Public Python surface.

>>> from iprobe import api
>>> probe = api.open_probe('layout.json', tech='tech.json', waveforms='waves/')
>>> probe.coverage['currentRmsFraction']
>>> probe.net('OUTP', metric='rms')['worst'][0]
>>> probe.table()['rows'][:5]
"""
from __future__ import division

from probecore.session import Session

from . import synthetic, waveforms
from .reliability import state_of


class Probe(object):
    def __init__(self, session, wave=None, user_map=None, lvs=None, tech=None):
        self.session = session
        self.state = state_of(session)
        self.loaded = None
        if wave is not None:
            self.load(wave, user_map, lvs, tech)

    def load(self, wave, user_map=None, lvs=None, tech=None):
        self.loaded = self.state.load(wave, user_map=user_map, lvs=lvs, tech=tech)
        return self.loaded

    @property
    def coverage(self):
        return self.loaded['coverage'] if self.loaded else None

    def net(self, net=None, **kw):
        return self.state.net(net, **kw)

    def table(self, wait=True, **kw):
        kw.setdefault('page_size', 5000)
        return self.state.table(wait=wait, **kw)

    def export(self, fmt='csv', **kw):
        return self.state.export(fmt, **kw)

    def map_template(self):
        from .map import template
        return template(self.state.map)


def open_probe(layout, tech=None, waveforms=None, user_map=None, lvs=None, labels=None, options=None, limits=None):
    """``limits``: a ``vl3d.tech.v1`` document (or any object with ``layers[].limits``)."""
    return Probe(Session(layout, tech=tech, labels=labels, options=options), waveforms, user_map, lvs, limits)


def demo():
    """A small fictional oscillator with waveforms: ``(layout, tech, waveforms)``."""
    return synthetic.demo_oscillator()


__all__ = ['Probe', 'open_probe', 'demo', 'waveforms', 'state_of']
