"""One CANPico as the app uses it (CAP-11, CAP-12, CAP-15 to CAP-19): listening, replay,
simulator, flood and scenario sessions run one after another in a worker thread, never the UI's; arming
and the car guard before anything transmits; Stop; and always offline at the end.

It needs no GTK. post(fn, *args) runs fn where the UI wants it (the app passes GLib.idle_add);
the listener's methods are called through it:

- state(state, reason): offline, starting, listen, ack, transmitting, idle (a scenario's wait,
  the board offline between steps) or stopping, and why it changed (None, or a sentence for
  people);
- event(event): the session's events (canpico.recorder's Started, Progress, RecordingStarted,
  RecordingStopped, RecordingFailed; for a replay, ReplayStarted, canpico.replayer's Progress,
  and ReplayEnded; for the simulator, SimStarted, canpico.simulator's Progress and Injected (a
  fault, CAP-18), and SimEnded;
  for a flood, FloodStarted, canpico.flood's Started, Progress and StepEnded, and FloodEnded;
  for a scenario, ScenarioStarted, canpico.scenario's events, and ScenarioEnded);
- armed(armed): bench mode armed or disarmed.
"""
from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass

from . import ecu, endtoend, flood, recorder, replayer, simulator
from . import scenario as scenarios
from .board import BoardError
from .monitor import Monitor
from .safety import ECU_SEEN, LISTEN, Arming, CarGuard, Refused
from .stopping import Stop

STATE_NAMES = {"offline": "Offline", "starting": "Starting", "listen": "Listen only", "ack": "Acknowledging",
               "transmitting": "Transmitting", "idle": "Idle", "stopping": "Stopping"}
STEP_STATES = {"listen": "listen", "acknowledge": "ack", "send": "transmitting", "simulate": "transmitting",
               "flood": "transmitting", "wait": "idle"}
_ids = itertools.count(1)


@dataclass
class ReplayJob:
    frames: list           # canpico.files.Frame, in time order
    speed: float = 1.0
    loop: bool = False
    what: str = "Replay"   # which page asked: Replay or Create


@dataclass
class ReplayStarted:
    job: ReplayJob
    refused: int           # frames on the ECU's request ID left out: not read requests


@dataclass
class ReplayEnded:
    job: ReplayJob
    result: replayer.Result


@dataclass
class SimJob:
    """The simulated ECU (CAP-15): a car's broadcast and answers to read requests."""
    profile: ecu.Profile
    held: bool = False                 # hold idle values instead of the made-up drive
    delay_ms: int = 0                  # before each answer
    unanswered: int = 0                # percent of read requests left unanswered
    broadcast_id: tuple | None = None  # (id, extended) instead of the car's
    what: str = "Simulate"
    sim: simulator.Simulation | None = None   # while it runs: for changing the delay and the share

    def values(self, t):
        """The values it sends t seconds in, by HELD's names."""
        return simulator.HELD if self.held else simulator.Drive().values(t)


@dataclass
class SimStarted:
    job: SimJob


@dataclass
class SimEnded:
    job: SimJob
    result: simulator.Result


@dataclass
class FloodJob:
    """A flood (CAP-17): frames made on the board, at a rate, in bursts, as fast as the bus takes
    them, or a ramp of rates."""
    plan: flood.Plan
    seconds: float | None = None       # None: until stopped (a ramp: its own length)
    ramp: list | None = None           # rates, frames a second
    step_seconds: float = 5.0
    what: str = "Flood"
    session: flood.Flood | None = None  # while it runs: for a new rate


@dataclass
class FloodStarted:
    job: FloodJob


@dataclass
class FloodEnded:
    job: FloodJob
    result: flood.Result


@dataclass
class ScenarioJob:
    """A test scenario (CAP-19): its steps in turn, then its report in folder."""
    scenario: scenarios.Scenario
    folder: str
    firmware: str | None = None        # the board's banner, for the report
    what: str = "Scenario"


@dataclass
class ScenarioStarted:
    job: ScenarioJob


@dataclass
class ScenarioEnded:
    job: ScenarioJob
    report: scenarios.Report
    paths: tuple | None                # (Markdown, JSON), or None if they couldn't be written
    error: str | None = None           # why they couldn't


@dataclass
class EndToEndJob:
    """End to end over Wi-Fi (CAP-20, #38): the simulator counting row 1's engine speed, and the
    node's stream received (canpico/endtoend.py)."""
    profile: ecu.Profile
    seconds: float = 30.0
    broadcast_id: tuple | None = None  # (id, extended) instead of the car's
    stream_port: int = endtoend.PORT
    group: str = endtoend.GROUP
    interface: str = "0.0.0.0"
    receiver: object = None            # a stand-in for endtoend.Receiver (tests): called to make one
    what: str = "End to end"


@dataclass
class EndToEndStarted:
    job: EndToEndJob


@dataclass
class EndToEndEnded:
    job: EndToEndJob
    run: endtoend.Run | None           # None: it couldn't run (why)
    why: str | None = None
    no_stream: bool = False            # why: no stream from a node was heard


NO_ACK = LISTEN            # seconds with nothing acknowledged before a replay, the simulator or a flood stops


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
        self._job = None                  # the replay or simulator running, if one is
        self._stopping = False            # Stop was pressed: nothing more is planned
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
            self._stopping = False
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
        if self.job_word:
            raise Refused(self.job_word)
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
        """Disarm: the beacon, a replay or the simulator stops, and listening goes on."""
        if self.beaconing:
            self.beacon(False)
        if self._job is not None:
            self.end_replay()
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

    def replay(self, job):
        """Transmit job's frames (a ReplayJob) at their timing, then go back to listening. Raises
        Refused unless armed, not recording, and 2 s of listening have passed with none of the
        ECU's traffic. On the board, the replayer stops at once if any of the ECU's traffic
        appears (back to listen-only, disarmed); after 2 s with nothing acknowledged it stops and
        the board goes offline. Frames on the ECU's request ID that aren't read requests are left
        out (ADR 0003)."""
        if not self.connected:
            raise Refused("Not connected")
        self.arming.check(self.id)
        if self.session is not None and self.session.recording is not None:
            raise Refused("Recording")
        if self.job_word:
            raise Refused(self.job_word)
        frames, _ = ecu.only_read_requests(job.frames)
        if not frames:
            raise Refused("Nothing to send")
        self.guard.check_start()
        if self.beaconing:
            self.beaconing = False
        self._switch(("replay", job))

    def simulate(self, job):
        """Run the simulated ECU (a SimJob) until end_replay() or Stop, then go back to listening.
        Refused as replay() is, and guarded the same way on the board: it stops at once if
        another ECU's traffic appears, and after 2 s with nothing acknowledged."""
        if not self.connected:
            raise Refused("Not connected")
        self.arming.check(self.id)
        if self.session is not None and self.session.recording is not None:
            raise Refused("Recording")
        if self.job_word:
            raise Refused(self.job_word)
        self.guard.check_start()
        if self.beaconing:
            self.beaconing = False
        self._switch(("simulate", job))

    def flood(self, job):
        """Flood the bus (a FloodJob) until its time is up, end_replay() or Stop, then go back to
        listening. Refused and guarded as replay() is."""
        if not self.connected:
            raise Refused("Not connected")
        self.arming.check(self.id)
        if self.session is not None and self.session.recording is not None:
            raise Refused("Recording")
        if self.job_word:
            raise Refused(self.job_word)
        job.plan.check()
        self.guard.check_start()
        if self.beaconing:
            self.beaconing = False
        self._switch(("flood", job))

    def end_to_end(self, job):
        """Run end to end over Wi-Fi (an EndToEndJob) until its time is up, end_replay() or Stop, then
        go back to listening. Refused and guarded as simulate() is. With no stream from a node, the
        CANPico isn't started: it listens again, and EndToEndEnded says why."""
        if not self.connected:
            raise Refused("Not connected")
        self.arming.check(self.id)
        if self.session is not None and self.session.recording is not None:
            raise Refused("Recording")
        if self.job_word:
            raise Refused(self.job_word)
        self.guard.check_start()
        if self.beaconing:
            self.beaconing = False
        self._switch(("endtoend", job))

    def flood_rate(self, rate):
        """A new rate for the flood running, frames a second."""
        job = self._job
        if isinstance(job, FloodJob) and job.session is not None:
            job.session.set_rate(rate)

    def run_scenario(self, job):
        """Run a scenario (a ScenarioJob), write its report, then go back to listening. One that
        transmits is refused as replay() is, and each of its steps that transmits is guarded the
        same way (canpico.scenario); one that only listens needs no arming."""
        if not self.connected:
            raise Refused("Not connected")
        sc = job.scenario
        if sc.transmits:
            self.arming.check(self.id)
        if self.session is not None and self.session.recording is not None:
            raise Refused("Recording")
        if self.job_word:
            raise Refused(self.job_word)
        if sc.transmits:
            self.guard.check_start()
        if self.beaconing:
            self.beaconing = False
        self._switch(("scenario", job))

    def inject_fault(self, fault):
        """Start a fault (a canpico.faults.Fault, CAP-18) in the simulator running, now, ending any
        under way. Refused unless simulating; faults.Invalid unless it can be made on this
        simulation (its bitrate and broadcast ID)."""
        job = self._job
        if not isinstance(job, SimJob) or job.sim is None:
            raise Refused("Not simulating")
        fault.check(self.bitrate, job.broadcast_id or (job.profile.id, job.profile.ext))
        job.sim.inject(fault)

    def sim_settings(self, delay_ms, unanswered):
        """Change the simulator's answer delay and unanswered share while it runs."""
        job = self._job
        if isinstance(job, SimJob):
            job.delay_ms, job.unanswered = int(delay_ms), int(unanswered)
            if job.sim is not None:
                job.sim.set(job.delay_ms, job.unanswered)

    @property
    def job(self):
        """The replay or simulator running, or None."""
        return self._job

    @property
    def replaying(self):
        return isinstance(self._job, ReplayJob)

    @property
    def simulating(self):
        return isinstance(self._job, SimJob)

    @property
    def flooding(self):
        return isinstance(self._job, FloodJob)

    @property
    def scenario_running(self):
        return isinstance(self._job, ScenarioJob)

    @property
    def end_to_end_running(self):
        return isinstance(self._job, EndToEndJob)

    @property
    def job_word(self):
        """Replaying, Simulating, Flooding, Running a scenario, Running end to end, or None: why
        something else is refused."""
        return ("Replaying" if self.replaying else "Simulating" if self.simulating else "Flooding" if self.flooding
                else "Running a scenario" if self.scenario_running
                else "Running end to end" if self.end_to_end_running else None)

    def end_replay(self):
        """Stop a replay, the simulator, a flood or a scenario and go back to listening (Stop goes offline)."""
        if self._job is not None and self.connected:
            self._switch((self.mode, False))

    def stop(self, reason="Stopped"):
        """Offline: drop what's pending and stop the session. Returns at once; the state goes to
        offline once the board has said OFFLINE (or been interrupted)."""
        with self.lock:
            self._next = None
            self._stopping = True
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
            if self._stopping:            # after Stop, only offline
                return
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
                if mode in ("replay", "simulate", "flood", "scenario", "endtoend"):
                    reason, carry_on = {"replay": self._replay, "simulate": self._simulate, "flood": self._flood,
                                        "scenario": self._scenario, "endtoend": self._end_to_end}[mode](beacon)
                    if carry_on:
                        continue
                    break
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

    def _replay(self, job):
        """Run one replay. Returns (reason, carry on): after it, listening again unless it failed or
        Stop was pressed."""
        self._job = job
        self.monitor.not_listening()
        _, refused = ecu.only_read_requests(job.frames)
        self.state = "transmitting"
        self.post(self.listener.state, "transmitting", None)
        self.post(self.listener.event, ReplayStarted(job, refused))
        def progress(e):
            if e.status:
                self.monitor.status_line(e.status)     # the header's TEC and REC while transmitting
            self.post(self.listener.event, e)
        try:
            result = replayer.replay(self.port, job.frames, speed=job.speed, loop=job.loop, bitrate=self.bitrate,
                                     stop=self._session_stop, on_event=progress, guard=True, no_ack=NO_ACK)
        except BoardError as e:
            return str(e), False
        finally:
            self._job = None
        return self._after(result, ReplayEnded(job, result))

    def _simulate(self, job):
        """Run the simulator: as _replay."""
        self._job = job
        self.monitor.not_listening()
        self.state = "transmitting"
        self.post(self.listener.state, "transmitting", None)
        self.post(self.listener.event, SimStarted(job))
        drive = simulator.Drive()

        def update(t):
            return simulator.scene(job.profile, simulator.HELD if job.held else drive.values(t))

        def progress(e):
            if isinstance(e, simulator.Progress) and e.status:
                self.monitor.status_line(e.status)
            self.post(self.listener.event, e)
        sim = simulator.Simulation(self.port, job.profile, bitrate=self.bitrate, delay_ms=job.delay_ms,
                                   unanswered=job.unanswered, stop=self._session_stop, on_event=progress,
                                   broadcast_id=job.broadcast_id, no_ack=NO_ACK)
        job.sim = sim
        try:
            result = sim.run(update)
        except BoardError as e:
            return str(e), False
        finally:
            job.sim = None
            self._job = None
        return self._after(result, SimEnded(job, result))

    def _flood(self, job):
        """Run a flood: as _replay."""
        self._job = job
        self.monitor.not_listening()
        self.state = "transmitting"
        self.post(self.listener.state, "transmitting", None)
        self.post(self.listener.event, FloodStarted(job))

        def progress(e):
            if isinstance(e, flood.Progress) and e.status:
                self.monitor.status_line(e.status)
            self.post(self.listener.event, e)
        session = flood.Flood(self.port, job.plan, bitrate=self.bitrate, stop=self._session_stop, on_event=progress,
                              guard=True, no_ack=NO_ACK)
        job.session = session
        try:
            result = session.run(seconds=job.seconds, ramp=job.ramp, step_seconds=job.step_seconds)
        except BoardError as e:
            return str(e), False
        finally:
            job.session = None
            self._job = None
        return self._after(result, FloodEnded(job, result))

    def _scenario(self, job):
        """Run a scenario, write its report: then as _replay. A failed check isn't a fault: it goes
        back to listening; a fault (a step that couldn't run, or the board not saying offline)
        goes offline, and the ECU's traffic gives listen-only, disarmed."""
        self._job = job
        self.monitor.not_listening()
        self.post(self.listener.event, ScenarioStarted(job))

        def progress(e):
            state = None
            if isinstance(e, scenarios.Guarding):
                state = "listen"
            elif isinstance(e, scenarios.StepStarted):
                state = STEP_STATES[e.step.kind]
            elif isinstance(e, scenarios.StepEnded) and e.outcome.counts.get("tec") is not None:
                c = e.outcome.counts
                self.monitor.status_line(f"CAN(TEC={c['tec']}, REC={c['rec']})")
            if state is not None:
                self.state = state
                self.post(self.listener.state, state, None)
            self.post(self.listener.event, e)
        try:
            report = scenarios.Run(job.scenario, self.port, bitrate=self.bitrate, stop=self._session_stop,
                                   on_event=progress, firmware=job.firmware, version=scenarios.version()).run()
        finally:
            self._job = None
        switching = self._session_stop.reason == "Switching"
        if report.result == "stopped":
            report.why = "Stopped."                  # Stop scenario, or Stop: not "Switching"
        paths = error = None
        try:
            paths = scenarios.write_report(report, job.folder)
        except OSError as e:
            error = f"The report couldn't be written: {e.strerror or e}"
        self.post(self.listener.event, ScenarioEnded(job, report, paths, error))
        with self.lock:
            planned = self._next is not None
            stopped = self._session_stop.requested and not switching
        if report.why == ECU_SEEN:
            self._disarm()
            self.mode = "listen"
            with self.lock:
                self._next = ("listen", False)
            self._set_state("starting", ECU_SEEN)
            return ECU_SEEN, True
        if report.result == "failed" and report.why:
            return report.why, False
        if stopped and not planned:
            return report.why, False
        if not planned:
            with self.lock:
                self._next = (self.mode, False)
        self._set_state("starting", None)
        return None, True

    def _end_to_end(self, job):
        """Run end to end: as _simulate. Waiting for the node's stream, the board is offline; the
        header says Transmitting once the simulator has started."""
        self._job = job
        self.monitor.not_listening()
        self.post(self.listener.event, EndToEndStarted(job))

        def progress(e):
            if isinstance(e, simulator.Started):
                self.state = "transmitting"
                self.post(self.listener.state, "transmitting", None)
            p = getattr(e, "progress", None)
            if p is not None and p.status:
                self.monitor.status_line(p.status)
            self.post(self.listener.event, e)
        try:
            run = endtoend.run(self.port, job.seconds, profile=job.profile, bitrate=self.bitrate,
                               broadcast_id=job.broadcast_id, stream_port=job.stream_port, group=job.group,
                               interface=job.interface, stop=self._session_stop, on_event=progress,
                               receiver=job.receiver() if job.receiver else None)
        except BoardError as e:
            return str(e), False
        except endtoend.Unavailable as e:
            run, why, no_stream = None, str(e), isinstance(e, endtoend.NoStream)
        else:
            why, no_stream = None, False
        finally:
            self._job = None
        if run is not None and run.sim is not None:
            return self._after(run.sim, EndToEndEnded(job, run))
        self.post(self.listener.event, EndToEndEnded(job, run, why, no_stream))   # the CANPico never started
        with self.lock:
            planned = self._next is not None
            stopped = self._session_stop.requested and self._session_stop.reason != "Switching"
        if stopped and not planned:
            return None, False
        if not planned:
            with self.lock:
                self._next = (self.mode, False)
        self._set_state("starting", None)
        return None, True

    def _after(self, result, ended):
        """After a replay, the simulator or a flood: (reason, carry on)."""
        self.last_result = result
        if result.state.get("status"):
            self.monitor.status_line(result.state["status"])
        self.post(self.listener.event, ended)
        switching = self._session_stop.reason == "Switching"
        with self.lock:
            planned = self._next is not None
            stopped = self._session_stop.requested and not switching
        why = result.why + "." if result.why and not result.why.endswith(".") else result.why
        if result.offline and result.state.get("offline") == "ecu":
            # The car guard on the board stopped it: back to listen-only, disarmed.
            self._disarm()
            self.mode = "listen"
            with self.lock:
                self._next = ("listen", False)
            self._set_state("starting", ECU_SEEN)
            return ECU_SEEN, True
        if result.failed:
            reason = why or "Stopped."
            if not result.offline:
                reason += " The CANPico didn't say it was offline."
            return reason, False
        if stopped and not planned:
            return why, False
        if not planned:                   # done: listening again, as before
            with self.lock:
                self._next = (self.mode, False)
        self._set_state("starting", None)
        return None, True

    def _event(self, event):
        if isinstance(event, recorder.Started):
            state = {"NORMAL": "transmitting", "ACK_ONLY": "ack", "LISTEN_ONLY": "listen"}[event.mode]
            self.state = state
            self.post(self.listener.state, state, None)
        self.post(self.listener.event, event)
