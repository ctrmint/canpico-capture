"""Stopping a session: one request, from a signal (the command line) or another thread (the app's
Stop button). Sessions check it at every pass of their loop and stop the board cleanly."""
import signal
from contextlib import contextmanager


class Stop:
    """A request to stop. request() only sets an attribute, so it's safe from a signal handler or
    another thread. The first reason given is kept."""

    def __init__(self):
        self.reason = None

    def request(self, reason="Stopped"):
        if self.reason is None:
            self.reason = reason

    @property
    def requested(self):
        return self.reason is not None


@contextmanager
def on_signals(stop):
    """While inside, Ctrl-C, SIGTERM and SIGHUP request a stop ("Stopped by SIGTERM"), also when a
    shell started this in the background, where SIGINT arrives ignored (#11, #16). SIGHUP stays
    ignored under nohup. A second signal changes nothing, so it can't cut the stop short. The
    handlers are put back as they were afterwards. Main thread only, as signal handlers are."""
    sigs = [signal.SIGINT, signal.SIGTERM]
    if signal.getsignal(signal.SIGHUP) is not signal.SIG_IGN:
        sigs.append(signal.SIGHUP)

    def handler(signum, frame):
        stop.request(f"Stopped by {signal.Signals(signum).name}")

    before = {sig: signal.signal(sig, handler) for sig in sigs}
    try:
        yield stop
    finally:
        for sig, h in before.items():
            signal.signal(sig, h)
