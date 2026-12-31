"""Simulation data for Iprobe: from a testbench to the current at every device terminal.

    from iprobe.sim import run
    run('waves/', netlist_file='tb.scs', stop='50n')

See docs/IPROBE_SIM.md.
"""
from .pipeline import ERRORS, convert, run, summary
from .tools import Tools
from .waveforms import read, validate

__all__ = ['ERRORS', 'Tools', 'convert', 'read', 'run', 'summary', 'validate']
