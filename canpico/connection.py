"""One CANPico as the app uses it (CAP-11, CAP-12): listening sessions run one after another in a
worker thread, never the UI's; arming and the car guard before anything transmits; Stop; and
always offline at the end.

It needs no GTK. post(fn, *args) runs fn where the UI wants it (the app passes GLib.idle_add);
the listener's methods are called through it:

- state(state, reason): offline, starting, listen, ack, transmitting or stopping, and why it
  changed (None, or a sentence for people);
- event(event): the session's events (canpico.recorder's Started, Progress, RecordingStarted,
  RecordingStopped, RecordingFailed);
- armed(armed): bench mode armed or disarmed.
"""
from __future__ import annotations

import itertools
import threading

from . import recorder
from .board import BoardError
from .monitor import Monitor
from .safety import ECU_SEEN, Arming, CarGuard, Refused
from .stopping import Stop

STATE_NAMES = {"offline": "Offline", "starting": "Starting", "listen": "Listen only", "ack": "Acknowledging",
               "transmitting": "Transmitting", "stopping": "Stopping"}
_ids = itertools.count(1)


class Listener:
    def state(self, state, reason):
        pass

    def event(self, event):
        pass

    def armed(self, armed):
        pass


class Connection:
    """The board at port. connect() starts listening (listen-only, whatever was used last time);
    set_mode() switches to acknowledging and back; beacon(True) transmits the bench beacon, armed
    and guarded; stop() takes it offline."""

    def __init__(self, port, post=None, listener=None, bitrate=500000, listening=recorder.Listening):
        self.port, self.bitrate = port, bitrate
        self.post = post or (lambda fn, *args: fn(*args))
        self.listener = listener or Listener()
        self.monitor = Monitor(bitrate)
        self.arming = Arming()
        self.guard = CarGuard(self.monitor)
        self._listening = listening
        self.lock = threading.Lock()
        self.id = None                    # a new one at every connection: arming is for one only
        self.state, self.reason = "offline", None
        self.mode, self.beaconing = "listen", False
        self.session = None
        self.thread = None
        self._next = None                 # the next session's (mode, beacon), or None to go offline
        self._session_stop = None
        self.last_result = None

    # Called from the UI thread.

    @property
    def connected(self):
        return self.thread is not None and self.thread.is_alive()

    def connect(self, bitrate=None):
        """Start listening: listen-only, not armed."""
        if self.connected:
            raise Refused("Already connected")
        if bitrate:
            self.bitrate = bitrate
        self.id = next(_ids)
        self._disarm()
        self.monitor.reset(self.bitrate)
        self.mode, self.beaconing = "listen", False
        with self.lock:
            self._next = ("listen", False)
        self._set_state("starting", None)
        self.thread = threading.Thread(target=self._worker, name=f"canpico {self.port}", daemon=True)
        self.thread.start()

    def set_mode(self, mode):
        """listen or ack. Switching restarts the session; not while recording."""
        if mode not in ("listen", "ack"):
            raise ValueError(mode)
        if not self.connected:
            raise Refused("Not connected")
        if self.session is not None and self.session.recording is not None:
            raise Refused("Recording")
        if mode == self.mode and not self.beaconing:
            return
        self.mode = mode
        self._switch((mode, False))

    def arm(self):
        """Bench mode, for this connection only. The UI asks first, naming what will transmit."""
        if not self.connected:
            raise Refused("Not connected")
        self.arming.arm(self.id)
        self.post(self.listener.armed, True)

    def disarm(self):
        if self.beaconing:
            self.beacon(False)
        self._disarm()

    def _disarm(self):
        was = self.arming.armed(self.id)
        self.arming.disarm()
        if was:
            self.post(self.listener.armed, False)

    @property
    def armed(self):
        return self.arming.armed(self.id)

    def beacon(self, on):
        """Transmit the bench beacon (on 0x0CBB0001, every 10 ms) or stop it. Raises Refused unless
        armed, and unless 2 s of listening have passed with none of the ECU's traffic."""
        if not on:
            if self.beaconing and self.connected:
                self.beaconing = False
                self._switch((self.mode, False))
            return
        if not self.connected:
            raise Refused("Not connected")
        self.arming.check(self.id)
        if self.session is not None and self.session.recording is not None:
            raise Refused("Recording")
        self.guard.check_start()
        self.beaconing = True
        self._switch((self.mode, True))

    def stop(self, reason="Stopped"):
        """Offline: drop what's pending and stop the session. Returns at once; the state goes to
        offline once the board has said OFFLINE (or been interrupted)."""
        with self.lock:
            self._next = None
            st = self._session_stop
        self._disarm()
        self.beaconing = False
        if st is not None:
            st.request(reason)
        if self.connected:
            self._set_state("stopping", None)

    def wait(self, timeout=None):
        """Wait for the worker to finish: True if it has."""
        t = self.thread
        if t is not None:
            t.join(timeout)
            return not t.is_alive()
        return True

    def close(self, timeout=10.0):
        """Stop and wait: for the window closing."""
        self.stop("Closed")
        return self.wait(timeout)

    def record_to(self, recording):
        if self.session is None:
            raise Refused("Not connected")
        self.session.record_to(recording)

    def stop_recording(self):
        if self.session is not None:
            self.session.stop_recording()

    def mark(self, note):
        if self.session is not None:
            self.session.mark(note)

    # The worker.

    def _switch(self, nxt):
        with self.lock:
            self._next = nxt
            st = self._session_stop
        if st is not None:
            st.request("Switching")
        self._set_state("starting", None)

    def _set_state(self, state, reason):
        self.state, self.reason = state, reason
        self.post(self.listener.state, state, reason)

    def _worker(self):
        reason = None
        try:
            while True:
                with self.lock:
                    nxt, self._next = self._next, None
                    if nxt is None:
                        break
                    self._session_stop = Stop()
                mode, beacon = nxt
                halt = self.guard.halt() if beacon else None
                session = self._listening(self.port, bitrate=self.bitrate, mode=mode, beacon=beacon,
                                          stop=self._session_stop, on_event=self._event,
                                          monitor=self.monitor, halt=halt)
                self.session = session
                try:
                    result = session.run()
                except BoardError as e:
                    reason = str(e)
                    break
                finally:
                    self.session = None
                self.last_result = result
                switching = self._session_stop.reason == "Switching"
                with self.lock:
                    planned = self._next is not None
                if result.failed or not result.offline:
                    reason = result.reason or "Stopped."
                    if not result.offline:
                        reason += " The CANPico didn't say it was offline."
                    if beacon and result.offline and result.reason == ECU_SEEN:
                        # The car guard stopped the beacon: back to listen-only, disarmed.
                        self._disarm()
                        self.beaconing, self.mode = False, "listen"
                        with self.lock:
                            self._next = ("listen", False)
                        self._set_state("starting", reason)
                        continue
                    break
                if not (switching or planned):
                    reason = result.reason
                    break
        except Exception as e:            # a bug here mustn't leave the UI thinking it's online
            reason = f"Stopped: {e}"
        finally:
            with self.lock:
                self._next = None
                self._session_stop = None
            self.beaconing = False
            self._disarm()
            self.state, self.reason = "offline", reason
            self.post(self.listener.state, "offline", reason)

    def _event(self, event):
        if isinstance(event, recorder.Started):
            state = {"NORMAL": "transmitting", "ACK_ONLY": "ack", "LISTEN_ONLY": "listen"}[event.mode]
            self.state = state
            self.post(self.listener.state, state, None)
        self.post(self.listener.event, event)
