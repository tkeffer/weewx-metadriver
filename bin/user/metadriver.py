#
#    Copyright (c) 2026 Tom Keffer <tkeffer@gmail.com>
#
#    See the file LICENSE.txt for your full rights.
#
"""Meta driver for running multiple WeeWX station drivers concurrently."""

import copy
import importlib
import logging
import queue
import threading

import weeutil.weeutil
import weewx
import weewx.drivers

log = logging.getLogger(__name__)

DRIVER_NAME = 'MetaDriver'
DRIVER_VERSION = '1.0'


class _ChildEngine:
    """An engine facade. It forwards events to the parent engine."""

    def __init__(self, parent_engine):
        self._parent_engine = parent_engine
        self.callbacks = {}

    def bind(self, event_type, callback):
        self.callbacks.setdefault(event_type, []).append(callback)

    def dispatchEvent(self, event):
        for callback in self.callbacks.get(event.event_type, []):
            callback(event)

    # If for some reason one of the drivers needs a property of the engine, refer it to
    # the "real" engine.
    def __getattr__(self, name):
        return getattr(self._parent_engine, name)


class _Child:
    def __init__(self, source, config_dict, engine, driver):
        self.source = source
        self.config_dict = config_dict
        self.engine = engine
        self.driver = driver


class MetaDriver(weewx.drivers.AbstractDevice):
    """Present several station drivers as one engine-facing device."""

    _JOIN_TIMEOUT = 5.0

    _FORWARDED_EVENTS = (
        weewx.STARTUP,
        weewx.PRE_LOOP,
        weewx.POST_LOOP,
        weewx.END_ARCHIVE_PERIOD,
        weewx.SHUTDOWN,
    )

    def __init__(self, config_dict, engine):
        self.station_types = weeutil.weeutil.option_as_list(
            config_dict[DRIVER_NAME].get('station_types'))
        if not self.station_types:
            raise ValueError("No station_types specified")
        self._children = []
        self._engine = engine
        self._packet_queue = queue.Queue()
        self._stop_event = threading.Event()
        self._worker_threads = []
        self._workers_started = False
        self._closed = False

        for station_type in self.station_types:
            try:
                station_config = config_dict[station_type]
            except (KeyError, TypeError):
                raise weewx.ViolatedPrecondition("MetaDriver station stanza '%s' was not found"
                                                 % station_type)

            driver_module_path = station_config['driver']

            # Each loader receives a private copy. In its copy, the `station_type` is set
            # correctly to its own station type. Making a copy also prevents one child from
            # changing another child's config_dict.
            child_config = config_dict.copy()
            child_config['Station']['station_type'] = station_type
            child_engine = _ChildEngine(engine)

            try:
                driver_module = importlib.import_module(driver_module_path)
                loader_function = getattr(driver_module, 'loader')
                child_driver = loader_function(child_config, child_engine)
            except Exception:
                log.exception("Unable to initialize child station '%s' (%s)",
                              station_type, driver_module_path)
                continue

            self._children.append(_Child(station_type, child_config, child_engine, child_driver))

        if not self._children:
            raise weewx.ViolatedPrecondition("MetaDriver could not initialize any child stations")

        self._primary = self._children[0].driver

        # Bind to any relevant events from the engine so we can forward them to the child stations
        for event_type in self._FORWARDED_EVENTS:
            engine.bind(event_type, self._dispatch_lifecycle)

    def _dispatch_lifecycle(self, event):
        for child in self._children:
            try:
                child.engine.dispatchEvent(event)
            except Exception:
                log.exception("Child station '%s' failed while handling event %s",
                              child.source, event.event_type)

    @property
    def hardware_name(self):
        return self._primary.hardware_name

    @property
    def altitude_vt(self):
        try:
            return self._primary.altitude_vt
        except NotImplementedError:
            # StationInfo uses an absent attribute to select the configured fallback altitude.
            raise AttributeError("Primary station does not provide altitude")

    @property
    def archive_interval(self):
        return self._primary.archive_interval

    def genStartupRecords(self, last_ts):
        return self._primary.genStartupRecords(last_ts)

    def genArchiveRecords(self, lastgood_ts):
        return self._primary.genArchiveRecords(lastgood_ts)

    def genLoopPackets(self):
        if self._closed:
            return

        self._start_workers()
        remaining = len(self._children)
        failures = 0
        try:
            while remaining:
                event = self._packet_queue.get()
                if event[0] == 'closed':
                    break
                if event[0] == 'packet':
                    yield event[1]
                else:
                    remaining -= 1
                    if event[2] is not None:
                        failures += 1

            if remaining == 0 and failures == len(self._children) and not self._closed:
                raise weewx.WeeWxIOError("All MetaDriver child stations failed")
        finally:
            self.closePort()

    def getTime(self):
        return self._primary.getTime()

    def setTime(self, *args, **kwargs):
        return self._primary.setTime(*args, **kwargs)

    def _start_workers(self):
        if self._workers_started:
            return
        for child in self._children:
            worker = threading.Thread(target=self._run_child, args=(child,),
                                      name='MetaDriver-%s' % child.source)
            worker.daemon = True
            self._worker_threads.append(worker)
            worker.start()
        self._workers_started = True

    def _run_child(self, child):
        failure = None
        try:
            for packet in child.driver.genLoopPackets():
                if self._stop_event.is_set():
                    break
                packet['source'] = child.source
                self._packet_queue.put(('packet', packet, None))
        except Exception as exception:
            failure = exception
            log.exception("Child station '%s' failed while generating loop packets",
                          child.source)
        finally:
            self._packet_queue.put(('done', child, failure))

    def closePort(self):
        if self._closed:
            return
        self._closed = True
        self._stop_event.set()

        for child in self._children:
            try:
                close_port = getattr(child.driver, 'closePort', None)
                if close_port:
                    close_port()
            except Exception:
                log.exception("Child station '%s' failed while closing", child.source)

        if self._workers_started:
            self._packet_queue.put(('closed', None, None))
            for worker in self._worker_threads:
                worker.join(self._JOIN_TIMEOUT)
                if worker.is_alive():
                    log.warning("Worker for child station '%s' did not stop", worker.name)


def loader(config_dict, engine):
    return MetaDriver(config_dict, engine)


def confeditor_loader():
    return MetaDriverConfEditor()


class MetaDriverConfEditor(weewx.drivers.AbstractConfEditor):
    @property
    def default_stanza(self):
        return """
[MetaDriver]
    # Run the listed station types concurrently. The first entry is primary.
    # Every listed station type must have its own stanza elsewhere in this file.
    station_types = ,

    # The driver to use:
    driver = weewx.drivers.metadriver
"""
