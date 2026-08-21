# MetaDriver

`MetaDriver` is a WeeWX driver that lets you run multiple station drivers
concurrently. It presents one device to the engine that looks like any other
WeeWX driver, then serializes all child loop packets into the normal WeeWX
processing pipeline.

## Installation

Install like any other driver:

    weectl extension install https://github.com/tkeffer/weewx-metadriver/archive/refs/heads/master.zip
    weectl station reconfigure --no-prompt --driver=user.metadriver

## Configuration

While the installation process will put a `[MetaDriver]` stanza in your
configuration file, you must do the rest of the configuration manually. The
`station_types` option should be filled in with a comma-separated list of
station types that you wish to run. Each type must exist as a top-level station
stanza, and each stanza must contain its normal `driver` option. For example, to
run both the Vantage driver and the Simulator driver:

``` ini
[Station]
    station_type = MetaDriver

[MetaDriver]
    # The first entry is the primary station.
    station_types = Vantage, Simulator
    driver = user.metadriver

[Vantage]
    # Configure the Vantage station as usual.
    driver = weewx.drivers.vantage
    ...

[Simulator]
    # Configure the simulator as usual.
    driver = weewx.drivers.simulator
    ...
```

## Primary station

The first station type in `station_types` is the primary station. The meta
driver will use all its member functions, such as `getTime()`, `setTime()`, and
`getArchiveRecord()`, *except* `genLoopPackets()`.

## `genLoopPackets()`

Each child has its own worker and writes to a shared queue. The engine receives
packets in worker arrival order, serializes them, then passes them on to the
regular WeeWX pipeline.

Every published packet contains a `source` key whose value is the station type,
such as `Vantage` or `Simulator`, allowing you to disambiguate where multiple
packets came from.

## Failures and shutdown

Initialization and runtime failures are logged with the child station name. If a
child fails permanently, it is removed from the live stream while healthy
children continue to run. If every child fails, the meta driver raises a WeeWX
I/O error rather than returning an empty stream forever. Failed children are not
restarted automatically. This is something we hope to add some day!

On shutdown, `MetaDriver` calls `closePort()` operation on every child, signals
all workers, and performs thread joins.

I believe that any WeeWX driver can be used as a child driver. If not, let me
know!

## Limitations

Only the primary driver is used for `genArchiveRecords()`. That means historical
archive records will be retrieved only from the primary driver. If the other
drivers are capable of hardware record generation, they will not be polled.

Only the time on the primary driver will be set and read.

# License & Copyright

Copyright (c) 2026 Tom Keffer <tkeffer@gmail.com>

See the file LICENSE.txt for your full rights.
