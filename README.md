# MetaDriver

`MetaDriver` is a WeeWX driver that lets one run multiple station drivers
concurrently. It presents one console-like device to the engine and serializes
all child loop packets into the normal WeeWX processing pipeline.

## Installation

Install like any other driver:

    weectl extension install 

## Configuration

Set the station type to `MetaDriver`, then add a `[MetaDriver]` stanza. The
`station_types` option should be filled in with a comma-separated list of
station types. Each type must exist as a top-level station stanza, and each
stanza must contain its normal `driver` option. For example:

``` ini
[Station]
    station_type = MetaDriver

[MetaDriver]
    # The first entry is the primary station.
    station_types = Vantage, Simulator
    driver = weewx.drivers.metadriver

[Vantage]
    # Configure the Vantage station as usual.
    driver = weewx.drivers.vantage
    ...

[Simulator]
    # Configure the simulator as usual.
    driver = weewx.drivers.simulator
    ...
```

An empty
`station_types` value, a missing child stanza, or a child stanza without a
`driver` option are all configuration errors. The utility `weectl station` can
create the `[MetaDriver]` stanza, but any child stanzas and their hardware
settings must still be done manually.

## Primary station

The first station type in `station_types` is the primary station. The meta
driver will use its `hardware_name`,
`altitude_vt`, `archive_interval`, clock methods, and startup and archive record
generators. Values for other stations are not used.

## Loop packets and provenance

Each child has its own worker and writes to a shared queue. The engine receives
packets in worker arrival order, serializes them, then passes them on to the
regular WeeWX pipeline.

Every published packet contains a `source` key whose value is the station type,
such as `Vantage` or `Simulator`.

Child service callbacks are isolated. A child receives its own lifecycle events
and its own loop packets through a private event-binding context before the
packet is published to the main engine, so a service attached to one child does
not process another child's loop packets.

## Failures and shutdown

Initialization and runtime failures are logged with the configured child station
name. A failed child is removed from the live stream while healthy children
continue to run. If every initialized child fails, the composite raises a
terminal WeeWX I/O error rather than returning an empty stream forever. Failed
children are not restarted automatically. This is something we hope to add some
day!

On shutdown, `MetaDriver` calls the available `closePort()` operation on every
child, signals all workers, and performs bounded joins. Child drivers do not
need any special changes to be used with the composite.

# License & Copyright

Copyright (c) 2026 Tom Keffer <tkeffer@gmail.com>

See the file LICENSE.txt for your full rights.
