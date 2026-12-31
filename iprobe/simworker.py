"""One simulation (or conversion) in a process of its own, driven by ``simjob.SimJob``.

The request is the first line of stdin (JSON); progress, result and failure are JSON lines on stdout. The
process ends the tools it started when it is terminated and also when stdin closes, so neither a cancelled
job nor a stopped service leaves a simulator running.
"""
from __future__ import print_function

import json
import os
import signal
import sys
import threading

from .sim import pipeline
from .sim.tools import Tools

#: first word of a progress message of the pipeline -> stage
STAGES = (('netlisting', 'netlist'), ('DUT', None), ('transient', 'simulate'), ('converting', 'convert'))


def _say(out, **event):
    out.write(json.dumps(event) + '\n')
    out.flush()


def _interrupt(signum, frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)      # once is enough; let the tool runner clean up
    raise KeyboardInterrupt()


def _watch(stream):
    while stream.readline():
        pass
    os.kill(os.getpid(), signal.SIGTERM)


def execute(request, progress):
    """Run ``request`` (see ``simjob.plan``); returns the pipeline's summary."""
    kind, args = request['kind'], dict(request['args'])
    if kind == 'convert':
        progress('converting an existing result')
        header, _, size = pipeline.convert(args.pop('netlist_file'), args.pop('result'), args.pop('out'), **args)
        return dict(pipeline.summary(header, size), notes=header.get('notes') or [])
    args['models'] = [tuple(m) for m in args.get('models') or []]
    return pipeline.run(args.pop('out'), tools=Tools(), progress=progress, **args)


def main():
    out = sys.stdout
    sys.stdout = sys.stderr                            # nothing else may write into the event stream
    request = json.loads(sys.stdin.readline())
    signal.signal(signal.SIGTERM, _interrupt)
    watcher = threading.Thread(target=_watch, args=(sys.stdin,))
    watcher.daemon = True

    def progress(message):
        _say(out, stage=next((s for word, s in STAGES if message.startswith(word)), None), message=message)
    try:
        watcher.start()
        _say(out, result=execute(request, progress))
        return 0
    except KeyboardInterrupt:
        _say(out, cancelled=True)
        return 3
    except pipeline.ERRORS as error:
        _say(out, error=str(error))
        return 1
    except Exception as error:                         # reported to the user like the others, with its type
        _say(out, error='%s: %s' % (type(error).__name__, error))
        return 1


if __name__ == '__main__':
    status = main()
    sys.stderr.flush()
    os._exit(status)                                   # the watcher thread still blocks on stdin
