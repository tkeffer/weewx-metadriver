#
#    Copyright (c) 2026 Tom Keffer <tkeffer@gmail.com>
#
#    See the file LICENSE.txt for your full rights.
#
"""Test the metadriver module.

To run, supply a path to the WeeWX source directory. For example,

    PYTHONPATH=~/git/weewx/src python -m pytest test_metadriver.py

"""
import threading
import time
import types
import unittest
from unittest.mock import patch

import weewx
import weewx.drivers
import user.metadriver as metadriver


class FakeEngine:
    """A minimal stand-in for weewx.engine.StdEngine, exposing only bind()."""

    def __init__(self):
        self.bindings = []

    def bind(self, event_type, callback):
        self.bindings.append((event_type, callback))


class RecordingDriver(weewx.drivers.AbstractDevice):
    """A lightweight, fully-featured fake driver used to exercise MetaDriver without any
    real hardware. Could probably be used for other tests as well."""

    def __init__(self, station_type, fail_loop_after=None, start_blocked=False):
        self.station_type = station_type
        self.fail_loop_after = fail_loop_after
        self.stop_event = threading.Event()
        self.block_event = threading.Event()
        if not start_blocked:
            self.block_event.set()
        self.calls = []
        self.closed = False

    @property
    def hardware_name(self):
        self.calls.append('hardware_name')
        return self.station_type

    @property
    def archive_interval(self):
        self.calls.append('archive_interval')
        return 300

    def genLoopPackets(self):
        n = 0
        while not self.stop_event.is_set():
            n += 1
            yield {'dateTime': n, 'usUnits': weewx.US}
            self.block_event.wait()
            # A short sleep releases the GIL, so that multiple worker threads get a fair
            # chance to interleave their packets.
            time.sleep(0.001)
            if self.fail_loop_after is not None and n >= self.fail_loop_after:
                raise weewx.WeeWxIOError("simulated loop failure in %s" % self.station_type)

    def genArchiveRecords(self, lastgood_ts):
        self.calls.append('genArchiveRecords')
        yield {'dateTime': lastgood_ts + 1, 'usUnits': weewx.US}
        yield {'dateTime': lastgood_ts + 2, 'usUnits': weewx.US}

    def genStartupRecords(self, last_ts):
        self.calls.append('genStartupRecords')
        yield {'dateTime': last_ts + 1, 'usUnits': weewx.US}

    def getTime(self):
        self.calls.append('getTime')
        return 123456789

    def setTime(self):
        self.calls.append('setTime')

    def closePort(self):
        self.calls.append('closePort')
        self.closed = True
        self.stop_event.set()
        self.block_event.set()


class StuckDriver(RecordingDriver):
    """A driver that does not release its loop when asked to close.

    Hardware can wedge, and then there is nothing the driver can do about it. Used to
    check that MetaDriver gives up on such a worker rather than waiting for good.
    """

    def closePort(self):
        self.calls.append('closePort')
        self.closed = True


class BareDriver(weewx.drivers.AbstractDevice):
    """A fake driver that implements only what's needed to load and loop. Everything else is
    left to the AbstractDevice defaults, which raise NotImplementedError."""

    def __init__(self, station_type):
        self.station_type = station_type
        self.stop_event = threading.Event()

    @property
    def hardware_name(self):
        return self.station_type

    def genLoopPackets(self):
        while not self.stop_event.is_set():
            yield {'dateTime': 1, 'usUnits': weewx.US}

    def closePort(self):
        self.stop_event.set()


def static_loader(driver):
    """Return a loader() function that ignores its arguments and returns 'driver'."""

    def loader(config_dict, engine):
        return driver

    return loader


def patch_children(children):
    """Patch metadriver.importlib.import_module() so that importing 'fake.<StationType>'
    returns a module whose loader() is children[<StationType>]."""

    def import_module(module_name):
        station_type = module_name.rsplit('.', 1)[-1]
        return types.SimpleNamespace(loader=children[station_type])

    return patch.object(metadriver.importlib, 'import_module', side_effect=import_module)


def make_config(station_types):
    config = {
        'Station': {'station_type': 'MetaDriver'},
        'MetaDriver': {'station_types': list(station_types)},
    }
    for station_type in station_types:
        config[station_type] = {'driver': 'fake.%s' % station_type}
    return config


class MetaDriverConfigTests(unittest.TestCase):
    """Test parsing of the [MetaDriver] stanza."""

    def test_missing_station_types_raises(self):
        config = {'MetaDriver': {}}
        with self.assertRaises(weewx.ViolatedPrecondition):
            metadriver.MetaDriver(config, FakeEngine())

    def test_empty_station_types_raises(self):
        config = {'MetaDriver': {'station_types': []}}
        with self.assertRaises(weewx.ViolatedPrecondition):
            metadriver.MetaDriver(config, FakeEngine())

    def test_first_station_type_is_primary(self):
        first = RecordingDriver('First')
        second = RecordingDriver('Second')
        config = make_config(['First', 'Second'])
        with patch_children({'First': static_loader(first), 'Second': static_loader(second)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            self.assertEqual(['First', 'Second'], meta.station_types)
            self.assertEqual('First', meta.hardware_name)
        finally:
            meta.closePort()


class MetaDriverBackwardCompatibilityTests(unittest.TestCase):
    """Test that children are loaded exactly the way StdEngine.setupStation() would."""

    def test_child_loader_receives_real_engine_and_config(self):
        engine = FakeEngine()
        config = make_config(['First'])
        received = {}

        def loader(config_dict, child_engine):
            child_engine.bind('SOME_EVENT', lambda: None)
            received['config_dict'] = config_dict
            received['engine'] = child_engine
            return RecordingDriver('First')

        with patch_children({'First': loader}):
            meta = metadriver.MetaDriver(config, engine)
        try:
            self.assertIs(engine, received['engine'])
            self.assertIs(config, received['config_dict'])
            self.assertEqual(1, len(engine.bindings))
        finally:
            meta.closePort()


class MetaDriverMergeTests(unittest.TestCase):
    """Test the merging of loop packets from multiple children."""

    def test_loop_packets_are_merged_and_tagged(self):
        first = RecordingDriver('First')
        second = RecordingDriver('Second')
        config = make_config(['First', 'Second'])
        with patch_children({'First': static_loader(first), 'Second': static_loader(second)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            loop_iter = meta.genLoopPackets()
            sources = set()
            for _ in range(200):
                packet = next(loop_iter)
                self.assertIn('source', packet)
                sources.add(packet['source'])
                if sources == {'First', 'Second'}:
                    break
            self.assertEqual({'First', 'Second'}, sources)
        finally:
            meta.closePort()

    def test_loop_does_not_start_until_gen_loop_packets_is_called(self):
        """Regression test: housekeeping chores (getTime(), archive_interval,
        genStartupRecords(), ...) must be able to run before any loop packets start
        flowing. That requires that the child's genLoopPackets() not be iterated until
        MetaDriver.genLoopPackets() is explicitly called."""
        first = RecordingDriver('First')
        config = make_config(['First'])
        with patch_children({'First': static_loader(first)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            # Perform typical startup housekeeping before ever calling genLoopPackets().
            self.assertEqual('First', meta.hardware_name)
            self.assertEqual(300, meta.archive_interval)
            self.assertEqual(123456789, meta.getTime())
            list(meta.genStartupRecords(0))

            # Give the worker thread ample opportunity to start looping on its own, if it
            # were going to.
            time.sleep(0.1)
            self.assertTrue(meta._merged_queue.empty(),
                            "Loop packets started flowing before genLoopPackets() was called")

            # Now explicitly start the loop, and confirm packets begin flowing.
            loop_iter = meta.genLoopPackets()
            packet = next(loop_iter)
            self.assertEqual('First', packet['source'])
        finally:
            meta.closePort()

    def test_loop_pauses_and_resumes_across_multiple_cycles(self):
        """Regression test: the loop/housekeeping cycle repeats for as long as WeeWX
        runs, not just once at startup. Every time the generator returned by
        genLoopPackets() is abandoned (mirroring WeeWX breaking out of the loop to do
        archive housekeeping), the child driver must stop producing packets; every time
        genLoopPackets() is called again, it must resume."""
        first = RecordingDriver('First')
        config = make_config(['First'])
        with patch_children({'First': static_loader(first)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            # First cycle: get a packet, then abandon the generator, as WeeWX does when
            # it breaks out of the loop to do housekeeping.
            loop_iter = meta.genLoopPackets()
            next(loop_iter)
            loop_iter.close()

            # Drain whatever handful of packets were already in flight at the moment of
            # the pause, then confirm no more show up.
            time.sleep(0.05)
            while not meta._merged_queue.empty():
                meta._merged_queue.get_nowait()
            time.sleep(0.1)
            self.assertTrue(meta._merged_queue.empty(),
                            "Loop packets kept flowing after genLoopPackets() was abandoned")

            # Simulate the housekeeping that WeeWX performs between cycles.
            self.assertEqual(123456789, meta.getTime())
            list(meta.genArchiveRecords(0))

            # Second cycle: packets must flow again.
            loop_iter2 = meta.genLoopPackets()
            packet = next(loop_iter2)
            self.assertEqual('First', packet['source'])
        finally:
            meta.closePort()

    def test_loop_is_recreated_not_resumed_across_cycles(self):
        """Regression test: a driver like Vantage requests a batch of LOOP packets over a
        connection that housekeeping calls (getTime(), genArchiveRecords(), ...) also use.
        Those calls invalidate any outstanding batch. If MetaDriver merely paused and later
        resumed the same genLoopPackets() generator (instead of closing it and creating a
        fresh one, as WeeWX does for a single driver run directly), resuming after
        housekeeping would try to read from an invalidated batch and fail."""
        first = SharedConnectionDriver('First')
        # Block after the very first packet, so the worker thread is pinned at a known
        # point (about to fetch the second packet of the batch) while the loop is
        # abandoned below. Without this, the unthrottled fake driver would race far ahead
        # of the test.
        first.block_event.clear()
        config = make_config(['First'])
        with patch_children({'First': static_loader(first)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            # First cycle: get a packet, then abandon the generator, as WeeWX does when it
            # breaks out of the loop to do housekeeping. The worker thread is now blocked,
            # waiting to fetch the batch's second packet.
            loop_iter = meta.genLoopPackets()
            next(loop_iter)
            loop_iter.close()
            time.sleep(0.05)

            # Let the worker thread notice the loop has been abandoned.
            first.block_event.set()
            time.sleep(0.05)

            # Simulate the housekeeping that WeeWX performs between cycles. This is what
            # invalidates any outstanding LOOP batch on real hardware.
            self.assertEqual(123456789, meta.getTime())
            list(meta.genArchiveRecords(0))

            # Second cycle: packets must flow again, without error. (A stale packet, left
            # over from the batch in flight at the moment of abandonment, may show up
            # first; keep reading until a packet from the new, post-housekeeping batch
            # appears.)
            loop_iter2 = meta.genLoopPackets()
            for _ in range(10):
                packet = next(loop_iter2)
                self.assertEqual('First', packet['source'])
        finally:
            meta.closePort()


class SharedConnectionDriver(weewx.drivers.AbstractDevice):
    """A fake driver that mimics real hardware drivers (e.g., Vantage) where
    genLoopPackets() requests a batch of packets over a connection that is shared with
    other AbstractDevice calls. Any of those other calls (here, simulated by _wakeup())
    "wakes up" the shared connection, which invalidates whatever LOOP batch might still be
    outstanding. If a paused genLoopPackets() generator were resumed instead of recreated,
    the next read would land on an invalidated batch and fail.

    block_event paces packet production: it is waited on after every yielded packet, so a
    test can pin the worker thread at a precisely known point by clearing it beforehand."""

    def __init__(self, station_type, batch_size=5):
        self.station_type = station_type
        self.batch_size = batch_size
        self.session_valid = False
        self.stop_event = threading.Event()
        self.block_event = threading.Event()
        self.block_event.set()

    @property
    def hardware_name(self):
        return self.station_type

    def _wakeup(self):
        # Simulates sending a command over the shared connection (e.g., Vantage's
        # wakeup_console()), which invalidates any outstanding LOOP batch request.
        self.session_valid = False

    def getTime(self):
        self._wakeup()
        return 123456789

    def genArchiveRecords(self, lastgood_ts):
        self._wakeup()
        return iter([])

    def genLoopPackets(self):
        while not self.stop_event.is_set():
            # Start a fresh batch request over the shared connection.
            self._wakeup()
            self.session_valid = True
            for _ in range(self.batch_size):
                if not self.session_valid:
                    raise weewx.WeeWxIOError(
                        "%s: read from a LOOP batch invalidated by an intervening "
                        "housekeeping call" % self.station_type)
                yield {'dateTime': 1, 'usUnits': weewx.US}
                self.block_event.wait()

    def closePort(self):
        self.stop_event.set()
        self.block_event.set()


class MetaDriverDelegationTests(unittest.TestCase):
    """Test that every AbstractDevice member, other than genLoopPackets(), is answered
    exclusively by the primary child."""

    def test_only_primary_answers_delegated_calls(self):
        first = RecordingDriver('First')
        second = RecordingDriver('Second')
        config = make_config(['First', 'Second'])
        with patch_children({'First': static_loader(first), 'Second': static_loader(second)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            self.assertEqual('First', meta.hardware_name)
            self.assertEqual(300, meta.archive_interval)
            self.assertEqual(123456789, meta.getTime())
            meta.setTime()
            self.assertEqual(
                [{'dateTime': 11, 'usUnits': weewx.US}, {'dateTime': 12, 'usUnits': weewx.US}],
                list(meta.genArchiveRecords(10)))
            self.assertEqual([{'dateTime': 21, 'usUnits': weewx.US}],
                             list(meta.genStartupRecords(20)))

            for call in ('hardware_name', 'archive_interval', 'getTime', 'setTime',
                         'genArchiveRecords', 'genStartupRecords'):
                self.assertIn(call, first.calls)
            self.assertEqual([], second.calls)
        finally:
            meta.closePort()

    def test_close_port_closes_all_children(self):
        first = RecordingDriver('First')
        second = RecordingDriver('Second')
        config = make_config(['First', 'Second'])
        with patch_children({'First': static_loader(first), 'Second': static_loader(second)}):
            meta = metadriver.MetaDriver(config, FakeEngine())

        meta.closePort()

        self.assertTrue(first.closed)
        self.assertTrue(second.closed)
        for worker in meta._workers.values():
            self.assertFalse(worker.thread.is_alive())


class MetaDriverFailureTests(unittest.TestCase):
    """Test the resilience policy: secondary failures are dropped, primary failures are
    fatal."""

    def test_secondary_load_failure_is_dropped(self):
        first = RecordingDriver('First')
        config = make_config(['First', 'Second'])

        def failing_loader(config_dict, engine):
            raise IOError("cannot open secondary")

        with patch_children({'First': static_loader(first), 'Second': failing_loader}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            self.assertEqual(['First'], list(meta._workers.keys()))
            self.assertEqual('First', meta.hardware_name)
        finally:
            meta.closePort()

    def test_primary_load_failure_propagates(self):
        config = make_config(['First'])

        def failing_loader(config_dict, engine):
            raise IOError("cannot open primary")

        with patch_children({'First': failing_loader}):
            with self.assertRaises(IOError):
                metadriver.MetaDriver(config, FakeEngine())

    def test_secondary_loop_failure_is_dropped_without_stopping_merge(self):
        first = RecordingDriver('First')
        second = RecordingDriver('Second', fail_loop_after=2)
        config = make_config(['First', 'Second'])
        with patch_children({'First': static_loader(first), 'Second': static_loader(second)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            loop_iter = meta.genLoopPackets()
            # 'Second' will fail after contributing exactly two packets. Drawing enough
            # packets guarantees we see both sources before it is dropped.
            sources = {next(loop_iter)['source'] for _ in range(500)}
            self.assertEqual({'First', 'Second'}, sources)

            # After the secondary's failure, the merge must keep running with just the
            # primary.
            recent_sources = {next(loop_iter)['source'] for _ in range(20)}
            self.assertEqual({'First'}, recent_sources)
        finally:
            meta.closePort()

    def test_primary_loop_failure_is_reraised_to_engine_thread(self):
        first = RecordingDriver('First', fail_loop_after=2)
        config = make_config(['First'])
        with patch_children({'First': static_loader(first)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            loop_iter = meta.genLoopPackets()
            with self.assertRaises(weewx.WeeWxIOError):
                for _ in range(50):
                    next(loop_iter)
        finally:
            meta.closePort()

    def test_not_implemented_error_passes_through_unchanged(self):
        bare = BareDriver('First')
        config = make_config(['First'])
        with patch_children({'First': static_loader(bare)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        try:
            with self.assertRaises(NotImplementedError):
                meta.getTime()
            with self.assertRaises(NotImplementedError):
                meta.setTime()
            with self.assertRaises(NotImplementedError):
                list(meta.genArchiveRecords(0))
            with self.assertRaises(NotImplementedError):
                _ = meta.archive_interval
        finally:
            meta.closePort()

    def test_close_port_warns_when_worker_exceeds_timeout(self):
        # A driver that stays blocked even after closePort(). One that releases its
        # loop, as most do, no longer reaches the timeout at all.
        first = StuckDriver('First', start_blocked=True)
        config = make_config(['First'])
        with patch_children({'First': static_loader(first)}):
            meta = metadriver.MetaDriver(config, FakeEngine())

        # Explicitly start the loop, and give the worker thread time to produce its first
        # packet and then block.
        loop_iter = meta.genLoopPackets()
        next(loop_iter)
        meta._JOIN_TIMEOUT = 0.05

        try:
            with self.assertLogs(metadriver.log, level='WARNING'):
                meta.closePort()
        finally:
            first.block_event.set()
            for worker in meta._workers.values():
                worker.thread.join(2.0)


if __name__ == '__main__':
    unittest.main()


class MetaDriverShutdownTests(unittest.TestCase):
    """Test that closing reaches a child that is blocked inside its loop."""

    def test_close_reaches_a_blocked_driver(self):
        """A driver waiting for hardware does not read its command queue.

        Drivers for hardware that pushes wait inside genLoopPackets() until something
        arrives, which may be minutes. closePort() has to reach them anyway, or every
        shutdown costs _JOIN_TIMEOUT per such driver.
        """
        blocked = RecordingDriver('Blocked', start_blocked=True)
        config = make_config(['Blocked'])
        with patch_children({'Blocked': static_loader(blocked)}):
            meta = metadriver.MetaDriver(config, FakeEngine())

        packets = meta.genLoopPackets()
        next(packets)                      # the child is now waiting in its loop
        start = time.time()
        meta.closePort()
        elapsed = time.time() - start

        self.assertTrue(blocked.closed)
        self.assertLess(elapsed, meta._JOIN_TIMEOUT)
        self.assertFalse(list(meta._workers.values())[0].thread.is_alive())

    def test_a_child_is_closed_once(self):
        """close() and the CLOSE command must not both reach the driver."""
        driver = RecordingDriver('Once')
        config = make_config(['Once'])
        with patch_children({'Once': static_loader(driver)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        meta.closePort()

        self.assertEqual(1, driver.calls.count('closePort'))

    def test_closing_twice_is_harmless(self):
        driver = RecordingDriver('Twice')
        config = make_config(['Twice'])
        with patch_children({'Twice': static_loader(driver)}):
            meta = metadriver.MetaDriver(config, FakeEngine())
        meta.closePort()
        meta.closePort()

        self.assertEqual(1, driver.calls.count('closePort'))
