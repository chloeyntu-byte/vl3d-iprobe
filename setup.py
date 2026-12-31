"""The metadata is in setup.cfg. The viewer plugin (manifest, web/ and examples/) is installed under
<prefix>/share/vl3d/plugins/iprobe, where "python -m probecore plugins" finds it."""
import io
import os
import re

from setuptools import setup

SHARE = 'share/vl3d/plugins/iprobe'


def version():
    """From the package's text: importing it needs the core, which may not be there yet."""
    with io.open(os.path.join('iprobe', '__init__.py'), encoding='utf-8') as handle:
        return re.search(r"^__version__ = '([^']+)'", handle.read(), re.M).group(1)


def plugin_files():
    out = [(SHARE, ['vl3d-extension.json'])]
    for folder in ('web', 'examples'):
        for base, dirs, files in os.walk(folder):
            dirs.sort()
            names = sorted(f for f in files if not f.startswith('.'))
            if names:
                out.append((SHARE + '/' + base.replace(os.sep, '/'), [os.path.join(base, f) for f in names]))
    return out


setup(version=version(), data_files=plugin_files())
