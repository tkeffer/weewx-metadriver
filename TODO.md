## Engine events
It should be possible for children to receive WeeWX engine events. The
Vantage driver depends on this. Should look something like:

```python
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

_FORWARDED_EVENTS = (
        weewx.STARTUP,
        weewx.PRE_LOOP,
        weewx.POST_LOOP,
        weewx.END_ARCHIVE_PERIOD,
        weewx.SHUTDOWN,
    )

```

## Sensor map
Need a sensor map.