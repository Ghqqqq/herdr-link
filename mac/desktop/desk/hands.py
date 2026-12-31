"""One background thread for Herdr and local work. Folder reads can outlive it.

The input loop asks and goes on. Results come back through a pipe and are taken
on the loop's own thread, so nothing else in the home needs a lock.
"""
from collections import deque
from concurrent.futures import Future
import os
import threading
import time


class Late(Exception):
    """No answer within the time limit."""

    def __init__(self):
        super().__init__("late")


_reading = set()
_lock = threading.Lock()


def read_folder(key, work, *args):
    # A volume or permission dialog can wait past the deadline and even past exit.
    with _lock:
        if key in _reading or len(_reading) >= 4:
            raise Late()
        _reading.add(key)
    future = Future()

    def run():
        try:
            try:
                value = work(*args)
            finally:
                with _lock:
                    _reading.remove(key)
        except Exception as error:
            future.set_exception(error)
        else:
            future.set_result(value)

    try:
        threading.Thread(target=run, name="desk-folder", daemon=True).start()
    except RuntimeError:
        with _lock:
            _reading.remove(key)
        raise Late() from None
    return future


class Job:
    def __init__(self, name, work, args, then, failed, limit, label, group, drop):
        self.name, self.work, self.args = name, work, args
        self.then, self.failed, self.label = then, failed, label
        self.group, self.drop = group or name, drop
        self.asked = time.monotonic()
        self.until = self.asked+limit
        self.over = False


class Hands:
    def __init__(self):
        self.jobs = deque()     # asked and not started
        self.done = deque()     # (job, result, error, when it ended)
        self.open = []          # asked and not finished, for the loop
        self.bell = threading.Condition()
        self.thread = None
        self.closed = False
        self.reader, self.writer = os.pipe()
        for fd in (self.reader, self.writer):
            os.set_blocking(fd, False)

    def fileno(self):
        return self.reader

    def ask(self, name, work, *args, then=None, failed=None, limit=3, label="", again=False, first=False, group="",
            drop=None, directory=None):
        """Run work(*args). A job of the same name that is still open is kept, or with again given up.

        group: with again, every open job of this group is given up. first: before all that wait.
        drop: what to do with a result that nobody wants any more.
        """
        if self.closed or self.busy(name) and not again:
            return False
        job = Job(name, work, args, then, failed, limit, label, group, drop)
        job.directory = directory
        if again:
            self.give_up([other for other in self.open if other.group == job.group or other.name == name])
        self.open.append(job)
        with self.bell:
            if first:
                self.jobs.appendleft(job)
            else:
                self.jobs.append(job)
            self.start()
            self.bell.notify()
        return True

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.work, name="desk-hands", daemon=True)
            self.thread.start()

    def give_up(self, jobs):
        """What has not started never starts. What runs is finished, and its result is thrown away."""
        with self.bell:
            for job in jobs:
                job.over = True
                if job in self.jobs:
                    self.jobs.remove(job)
                    self.open.remove(job)

    def busy(self, *names):
        return any(job.name in names and not job.over for job in self.open)

    def holds(self, *names):
        """The same, or it was given up and still occupies the thread."""
        return any(job.name in names for job in self.open)

    def waiting(self, now, after=.4):
        """What to say about a job that takes long."""
        return next((job.label for job in self.open if job.label and not job.over and now-job.asked >= after), "")

    def deadlines(self, now, after=.4):
        for job in self.open:
            if not job.over:
                yield job.until
                if job.label and job.asked+after > now:
                    yield job.asked+after

    def work(self):
        while True:
            with self.bell:
                while not self.jobs and not self.closed:
                    self.bell.wait()
                if self.closed:
                    return
                job = self.jobs.popleft()
            if job.directory is None:
                self.deliver(self.run(job))
            else:
                try:
                    read = read_folder(job.directory, self.run, job)
                except Late as error:
                    self.deliver((job, None, error, time.monotonic()))
                else:
                    read.add_done_callback(lambda future: self.deliver(future.result()))

    def deliver(self, ended):
        with self.bell:             # after closing, the pipe may already belong to somebody else
            if self.closed:
                self.throw(*ended[:2])
                return
            self.done.append(ended)
            try:
                os.write(self.writer, b".")
            except OSError:
                pass                # already readable

    @staticmethod
    def run(job):
        result = error = None
        if job.over or time.monotonic() >= job.until:
            error = Late()              # nobody waits for it any more, so it must not start now
        else:
            try:
                result = job.work(*job.args)
            except Exception as e:      # reported on the loop's thread
                error = e
        return job, result, error, time.monotonic()

    @staticmethod
    def throw(job, result):
        if job.drop and result is not None:
            job.drop(result)

    def take(self):
        """Hand out what is finished, and what took too long. True when there was something."""
        try:
            while os.read(self.reader, 4096):
                pass
        except OSError:
            pass
        found = []
        while self.done:
            job, result, error, at = self.done.popleft()
            self.open.remove(job)
            if job.over or error is None and at >= job.until:       # given up before, or finished too late
                self.throw(job, result)
                result, error = None, Late()
            found.append((job, result, error))
        now = time.monotonic()
        late = [job for job in self.open if not job.over and now >= job.until]
        trouble = None
        for job, result, error in found+[(job, None, Late()) for job in late]:
            if job.over:
                continue
            self.give_up([job])
            job.over = True
            try:
                if error is None and job.then:
                    job.then(result)
                elif error is not None and job.failed:
                    job.failed(error)
            except Exception as e:      # the other results are not to blame
                trouble = trouble or e
        if trouble:
            raise trouble
        return bool(found or late)

    def close(self):
        """The end of the home. Nothing that waits is started any more, and nothing new is taken."""
        with self.bell:
            if self.closed:
                return
            self.closed = True
            self.jobs.clear()
            self.open.clear()
            for job, result, *_ in self.done:
                self.throw(job, result)
            self.done.clear()
            os.close(self.reader)
            os.close(self.writer)
            self.bell.notify_all()
