"""Saving files."""
import os
import tempfile

from . import Failure


def write_file(path, data, mode=0o600):
    """Replace a file in one step, so that a power cut leaves the old or the new one."""
    if isinstance(data, str):
        data = data.encode('utf8')
    folder = os.path.dirname(path)
    try:
        fd, tmp = tempfile.mkstemp(prefix='.new-', dir=folder)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        raise Failure('disk') from None
