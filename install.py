#
#    Copyright (c) 2026 Tom Keffer <tkeffer@gmail.com>
#
#    See the file LICENSE.txt for your full rights.
#
"""Installer for the WeeWX meta-driver"""

from weecfg.extension import ExtensionInstaller

VERSION = "1.0.0"


def loader():
    return MetaDriverInstaller()


class MetaDriverInstaller(ExtensionInstaller):
    def __init__(self):
        super(MetaDriverInstaller, self).__init__(
            version=VERSION,
            name='MetaDriver',
            description='Meta driver that can run multiple station instances concurrently',
            author="Thomas Keffer",
            author_email="tkeffer@gmail.com",
            files=[('bin/user', ['bin/user/metadriver.py'])]
        )
