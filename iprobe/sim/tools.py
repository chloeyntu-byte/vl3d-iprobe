"""Where the simulator and the netlister are, and how to start them. Nothing here is site specific.

Settings come from (first match wins) the caller, the environment, and the JSON file named by
IPROBE_CONFIG (default: ~/.config/iprobe/config.json):

    IPROBE_SPECTRE      spectre        command of the simulator
    IPROBE_VIRTUOSO     virtuoso       command of the netlister
    IPROBE_ENV_SCRIPT   envScript      shell script sourced before either tool (paths, licence)
    IPROBE_WRAPPER      wrapper        command put in front of a tool run, e.g. a queue or licence lock;
                                       "{resource}" becomes "spectre" or "virtuoso"
    IPROBE_DISPLAY      display        X display for the batch netlister, e.g. ":5"
                        env            object of extra environment variables
"""
from __future__ import print_function

import json
import os
import shlex
import shutil
import signal
import subprocess

KEYS = {'spectre': 'IPROBE_SPECTRE', 'virtuoso': 'IPROBE_VIRTUOSO', 'envScript': 'IPROBE_ENV_SCRIPT',
        'wrapper': 'IPROBE_WRAPPER', 'display': 'IPROBE_DISPLAY'}


class ToolError(Exception):
    pass


class Tools(object):
    def __init__(self, **given):
        self.settings = {'spectre': 'spectre', 'virtuoso': 'virtuoso', 'env': {}}
        path = os.environ.get('IPROBE_CONFIG') or os.path.join(os.path.expanduser('~'), '.config', 'iprobe',
                                                              'config.json')
        if os.path.isfile(path):
            try:
                with open(path) as fh:
                    self.settings.update(json.load(fh))
            except (OSError, IOError, ValueError) as error:
                raise ToolError('cannot read the settings %s: %s' % (path, error))
        elif os.environ.get('IPROBE_CONFIG'):
            raise ToolError('IPROBE_CONFIG names a file that does not exist: %s' % path)
        for key, variable in KEYS.items():
            if os.environ.get(variable):
                self.settings[key] = os.environ[variable]
        for key, value in given.items():
            if value:
                self.settings[key] = value

    def available(self, tool):
        """True when the command can be found (an env script may still have to provide it)."""
        command = shlex.split(self.settings[tool])
        return bool(command) and (shutil.which(command[0]) is not None or bool(self.settings.get('envScript')))

    def run(self, tool, arguments, cwd, log, timeout=None, env=None):
        """Run to completion; stdout and stderr go to `log`. Returns the exit code."""
        command = shlex.split(self.settings[tool]) + list(arguments)
        script = self.settings.get('envScript')
        if script:
            if not os.path.isfile(script):
                raise ToolError('the environment script does not exist: %s' % script)
            command = ['bash', '-c', '. "$1" >/dev/null 2>&1; shift; exec "$@"', 'iprobe', script] + command
        elif shutil.which(command[0]) is None:
            raise ToolError('%s is not on PATH. Set %s, or IPROBE_ENV_SCRIPT to the script that sets up the tools'
                            % (command[0], KEYS[tool]))
        wrapper = self.settings.get('wrapper')
        if wrapper:
            command = [w.replace('{resource}', tool) for w in shlex.split(wrapper)] + command
        environment = dict(os.environ)
        for key, value in dict(self.settings.get('env') or {}, **(env or {})).items():
            environment[key] = str(value)
        with open(log, 'wb') as out:
            try:
                process = subprocess.Popen(command, cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                                           stdin=subprocess.DEVNULL, env=environment, preexec_fn=os.setsid)
            except OSError as error:
                raise ToolError('cannot start %s: %s' % (command[0], error))
            try:
                code = process.wait(timeout=timeout)
                if code == 127:
                    raise ToolError('%s was not found (or one of its libraries). Set %s, or IPROBE_ENV_SCRIPT to '
                                    'the script that sets up the tools; see %s'
                                    % (self.settings[tool], KEYS[tool], log))
                return code
            except subprocess.TimeoutExpired:
                raise ToolError('%s did not finish within %d s' % (tool, timeout))
            finally:
                if process.poll() is None:             # timeout or interrupt: stop the whole group we started
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
