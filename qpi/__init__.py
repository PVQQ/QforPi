"""QPi: a proxy gateway for the Raspberry Pi, built on Xray-core."""
import os

HOME = os.environ.get('QPI_HOME', '/etc/qpi')
DATA = os.environ.get('QPI_DATA', '/var/lib/qpi')
RUN = os.environ.get('QPI_RUN', '/run/qpi')
LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
XRAY = os.environ.get('QPI_XRAY', LIB + '/bin/xray')
RULES = os.environ.get('QPI_RULES', LIB + '/rules')
USER = 'qpi'
REPO = 'PVQQ/QPi'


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
