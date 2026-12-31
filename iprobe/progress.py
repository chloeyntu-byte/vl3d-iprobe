"""What a request is doing, for a client that waits for it.

A client that wants to know sends ``task: "<any text>"`` in a request and asks ``GET /iprobe/progress/<the same text>`` from time
to time. The code that does the work names the stage it enters (``stage``) and, where the amount of work is known, how much of it is done
(``count``). Outside such a request both do nothing. Nothing is estimated here but the remaining time, and that only from the speed
of the present stage so far.
"""
from __future__ import division

import collections
import contextlib
import threading
import time

from probecore import progress as told

KEEP = 64
_local = threading.local()
_tasks = collections.OrderedDict()
_lock = threading.Lock()


def remaining(took, fraction, since=0.0):
    """Seconds left when ``fraction`` was done after ``took`` seconds, ``since`` seconds ago; None while that says little, and for
    the last moments, where what is not counted weighs too much."""
    if fraction is None or not 0.1 <= fraction < 1.0 or took < 1.0:
        return None
    left = took * (1.0 - fraction) / fraction - since
    return round(left, 1) if left >= 2.0 else None


class Task(object):
    def __init__(self):
        self.started = self.entered = time.time()
        self.stage = self.detail = self.done = self.total = self.counted = self.finished = None
        self.failed = False

    def to_dict(self):
        now = self.finished or time.time()
        out = {'state': 'failed' if self.failed else 'done' if self.finished else 'running', 'stage': self.stage, 'elapsedS': round(now - self.started, 2),
               'stageS': round(now - self.entered, 2)}
        if self.detail:
            out['detail'] = self.detail
        if self.total:
            out.update(done=self.done, total=self.total, fraction=round(self.done / float(self.total), 4))
            left = remaining(self.counted - self.entered, out['fraction'], now - self.counted)
            if left is not None:
                out['etaS'] = left
        return out


@contextlib.contextmanager
def on(name):
    """Work done in this block, by this thread, is reported as task ``name`` (nothing when there is none). A block that ends has
    done all it counted; one that is left by an error has failed and keeps its count."""
    if not name:
        yield None
        return
    task = Task()
    with _lock:
        _tasks[str(name)] = task
        while len(_tasks) > KEEP:
            _tasks.popitem(last=False)
    before, _local.task = getattr(_local, 'task', None), task
    try:
        yield task
        if task.total:
            count(task.total, task.total)
    except BaseException:
        task.failed = True
        raise
    finally:
        _local.task = before
        task.finished = time.time()


def stage(name, detail=None):
    told.stage(name, detail)                          # a command line, or a job
    task = getattr(_local, 'task', None)
    if task is not None:
        if name != task.stage:
            task.stage, task.entered = name, time.time()
        task.detail, task.done, task.total = detail, None, None


def step(name):
    """Like ``stage``, for work that is also a part of something larger: while a larger stage is counted, that one is reported."""
    task = getattr(_local, 'task', None)
    if task is not None and not task.total:
        stage(name)


def count(done, total, detail=None):
    """``done`` of ``total`` of the present stage, in any unit that is proportional to the time it takes."""
    told.count(done, total, detail)
    task = getattr(_local, 'task', None)
    if task is not None:
        if done != task.done or total != task.total:
            task.counted = time.time()
        task.done, task.total = done, total
        if detail is not None:
            task.detail = detail


def read(name):
    task = _tasks.get(str(name))
    return task.to_dict() if task is not None else {'state': 'unknown'}
