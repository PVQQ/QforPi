"""QforPi: a proxy gateway for the Raspberry Pi, built on Xray-core."""
import os

HOME = os.environ.get('QFORPI_HOME', '/etc/qforpi')
DATA = os.environ.get('QFORPI_DATA', '/var/lib/qforpi')
RUN = os.environ.get('QFORPI_RUN', '/run/qforpi')
LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
XRAY = os.environ.get('QFORPI_XRAY', LIB + '/bin/xray')
RULES = os.environ.get('QFORPI_RULES', LIB + '/rules')
USER = 'qforpi'
REPO = 'PVQQ/QforPi'


def _version():
    try:
        with open(LIB + '/VERSION', encoding='utf8') as f:
            return f.read().strip()
    except OSError:
        return 'dev'


VERSION = _version()


class Failure(Exception):
    """An error for the page. The key names a line in labels.tsv."""

    def __init__(self, key, value=''):
        super().__init__(key)
        self.key, self.value = key, value
