"""A stand-in for spectre-lt that serves one file on disk and only knows which of its pieces are verified."""
import threading
from unittest import SkipTest
from types import SimpleNamespace

try:
    from spectre_lt import stream
except ImportError:
    stream = None


def piece_file(*args, **kwargs):
    if stream is None:
        raise SkipTest("Install spectre-lt 0.4 or later to exercise growing files")
    kwargs.setdefault("rpc_client", SimpleNamespace(call=lambda *args, **kwargs: {"ok": True}))
    return stream.LtPieceFile(*args, **kwargs)


class Engine:
    def __init__(self, path, size, width, *, offset=0, index=0):
        self.path, self.size, self.width, self.offset, self.index = path, size, width, offset, index
        self.first, self.last = offset // width, (offset + size - 1) // width
        self.verified = set()
        self.written = {}       # piece -> how many of its first bytes are on disk, not hashed yet
        self.changed = threading.Condition()
        self.asked = []
        self.jumps = []         # file offsets a reader said it jumps to
        self.early = []         # file offsets of the reads that accepted unverified bytes

    def verify(self, *pieces):
        with self.changed:
            self.verified.update(pieces or range(self.first, self.last + 1))
            self.changed.notify_all()

    def write(self, piece, length):
        with self.changed:
            self.written[piece] = length
            self.changed.notify_all()

    def meta(self):
        ranges = [[i, i] for i in sorted(self.verified)]
        head = self.first
        while head in self.verified:
            head += 1
        return dict(file_index=self.index, file_name=self.path.name, file_path=str(self.path), file_size=self.size,
                    file_offset=self.offset, piece_length=self.width, first_piece=self.first, last_piece=self.last,
                    shared_pieces=[], disk_ranges=ranges, verified_ranges=ranges,
                    prefix=min(self.size, max(0, head * self.width - self.offset)),
                    complete=len(self.verified) > self.last - self.first,
                    dl=dict(speed=0, progress=0.0, state='downloading', eta=0))

    def rpc(self, command, **request):
        self.asked.append(command)
        with self.changed:
            if command == 'wait_piece':
                wanted, start = request['piece_index'], request['read_offset']
                early = request.get('verified', True) is False
                if request.get('seek_offset') is not None:
                    self.jumps.append(request['seek_offset'])
                if early:
                    self.early.append(start)
                base = wanted * self.width - self.offset
                there = lambda: base + self.written.get(wanted, 0) if early else 0
                if not self.changed.wait_for(lambda: wanted in self.verified or there() > start, request['wait_timeout']):
                    return dict(ok=True, ready=False)
                if wanted not in self.verified:
                    data = self.path.read_bytes()[start:min(there(), start + request['read_size'])]
                    return dict(self.meta(), ok=True, ready=True, piece=wanted, disk_verified=False,
                                unverified=True, data_offset=start, ram_bytes=data)
                return dict(self.meta(), ok=True, ready=True, piece=wanted, disk_verified=True)
            return dict(self.meta(), ok=True)


def reader(case, engine):
    """The public reader backed by a per-test in-memory daemon."""
    pieces = piece_file('a' * 40, meta=engine.meta(), rpc_client=SimpleNamespace(call=engine.rpc))
    case.addCleanup(pieces.close)
    case.assertTrue(pieces.start())
    return pieces
