"""Transmitting is deliberate (CAP-12, ADR 0003 decision 5).

- Arming: bench mode is armed per connection, and never remembered. A new connection, or a new
  Arming (the app restarting), starts disarmed.
- The car guard: before transmitting, 2 s of listening with none of the ECU's traffic on the bus;
  during a run, a stop as soon as it appears. It's only a heuristic: a sleeping ECU is silent,
  and nothing tells a bench from a car electrically (ADR 0002). Arming is the real safeguard.
"""
from __future__ import annotations

import time

LISTEN = 2.0          # seconds of listening before transmitting
NO_ACK = 200          # acknowledge errors in a transmitting run that mean nothing is acknowledging
ECU_SEEN = "Stopped: the ECU's traffic is on the bus."
NOT_ACKED = "Stopped: nothing is acknowledging."


class Refused(Exception):
    """Transmitting was refused. The message says why, for people."""


class Arming:
    """Bench mode for one connection. Nothing here is ever saved."""

    def __init__(self):
        self._armed_for = None

    def arm(self, connection):
        if connection is None:
            raise Refused("Not connected")
        self._armed_for = connection

    def disarm(self):
        self._armed_for = None

    def armed(self, connection):
        return connection is not None and self._armed_for == connection

    def check(self, connection):
        if not self.armed(connection):
            raise Refused("Bench mode isn't armed")


class CarGuard:
    """Looks for the ECU's own traffic in what a Monitor has seen (canpico.ecu.is_ecu_traffic)."""

    def __init__(self, monitor, clock=time.time):
        self.monitor, self.clock = monitor, clock

    def wait_left(self):
        """Seconds of listening still needed before transmitting may start (0 when enough)."""
        since = self.monitor.listening_since
        if since is None:
            return LISTEN
        return max(0.0, since + LISTEN - self.clock())

    def check_start(self):
        """Raise Refused unless 2 s of listening have passed with none of the ECU's traffic in them."""
        if self.monitor.listening_since is None:
            raise Refused("Not listening")
        if self.wait_left() > 0:
            raise Refused("Listening first")
        seen = self.monitor.ecu_seen
        if seen is not None and seen >= self.clock() - LISTEN:
            raise Refused("The ECU's traffic is on the bus")

    def halt(self):
        """For a transmitting run starting now: a function giving the reason to stop it, else None.
        It stops once any of the ECU's traffic appears, or once nothing is acknowledging."""
        ecu0, ack0 = self.monitor.counts()

        def halt():
            ecu_frames, acks = self.monitor.counts()
            if ecu_frames > ecu0:
                return ECU_SEEN
            if acks - ack0 >= NO_ACK:
                return NOT_ACKED
            return None
        return halt
