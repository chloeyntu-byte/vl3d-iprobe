"""Iprobe: simulated currents on the layout, and the current density they cause.

``iprobe.sim`` produces the waveforms, ``iprobe.map`` places them on the layout, ``iprobe.currents`` turns them
into currents per routed segment, ``iprobe.reliability`` compares densities with limits. ``iprobe.api`` is the
Python surface, ``iprobe.pack`` the HTTP one, ``python -m iprobe`` the command line.
"""
import probecore  # noqa: F401  before numpy: it keeps the linear algebra to one thread

__version__ = '0.1.0'      # the plugin's vl3d-extension.json must say the same (tests/test_iprobe.py)
