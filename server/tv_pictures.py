"""Subtitles kept as pictures (Blu-ray, DVD, broadcast), rewritten as WebVTT cues that hold one PNG each.

A process of its own, so that the server only pages the file as it does for text:
    tv_pictures.py CODEC TRACK BEGIN OUTPUT ffmpeg [options] -i FILM
FFmpeg takes the packets out of the film and changes nothing. BEGIN is the time its clock shows at the first picture:
zero, except in a transport stream. The text of a cue is
"x y width height canvas-width canvas-height PNG-in-base64". Cues of the same start belong together."""
from base64 import b64encode
from contextlib import closing
import os
import signal
import struct
import subprocess
import sys
import time
import zlib

# A film can come from anywhere. Whatever is in it, these keep the memory and the time bounded.
MAX_FILE = 96 * 1024**2     # a long film with full sentences takes about 20 MiB
MAX_CUE = 1024**2           # all pictures of one moment; tv_stream_media.MAX_CUE_BYTES
MAX_PIXELS = 4096 * 2304
MAX_PACKET = 4 * 1024**2
MAX_KEPT = 16 * 1024**2     # Blu-ray pictures of one epoch, still packed
PACKET_SECONDS = 5          # of processor time for the pictures of one packet, which take milliseconds
FILM_SECONDS = 600          # and for the whole film, which takes about ten
UNKNOWN_SECONDS = 10        # a last picture that nothing takes away
unpack = struct.unpack_from


def png(width, height, pixels, palette):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    palette = palette[:max(pixels) + 1]
    rows = b''.join(b'\0' + pixels[i:i + width] for i in range(0, width * height, width))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 3, 0, 0, 0))
            + chunk(b'PLTE', b''.join(bytes(c[:3]) for c in palette)) + chunk(b'tRNS', bytes(c[3] for c in palette))
            + chunk(b'IDAT', zlib.compress(rows, 6)) + chunk(b'IEND', b''))


def cue(x, y, width, height, pixels, palette, canvas):
    """The text of a cue, without the empty rows that many discs put around a line. None for an empty picture."""
    checked(*canvas)
    drawn = pixels.translate(bytes(1 if i < len(palette) and palette[i][3] else 0 for i in range(256)))
    first, last = drawn.find(1) // width, drawn.rfind(1) // width
    if first < 0:
        return None
    image = png(width, last - first + 1, pixels[first * width:(last + 1) * width], palette)
    text = f'{x} {y + first} {width} {last - first + 1} {canvas[0]} {canvas[1]} {b64encode(image).decode()}'
    return text


def rgba(y, cr, cb, alpha, hd):
    y, cr, cb = 1.1644 * (y - 16), cr - 128, cb - 128
    r, g, b = ((y + 1.7927 * cr, y - .2132 * cb - .5329 * cr, y + 2.1124 * cb) if hd else
               (y + 1.5960 * cr, y - .3918 * cb - .8130 * cr, y + 2.0172 * cb))
    return tuple(max(0, min(255, round(v))) for v in (r, g, b, alpha))


def checked(width, height):
    if not (0 < width <= 4096 and 0 < height <= 4096 and width * height <= MAX_PIXELS):
        raise ValueError('picture size')
    return width * height


class Pgs:
    """Blu-ray. Palettes and pictures stay known within an epoch: a later set may only name them again."""
    def __init__(self):
        self.palettes, self.objects, self.kept = {}, {}, 0

    def __call__(self, data, _):
        at, shown, canvas, colours = 0, [], (1920, 1080), 0
        while at + 3 <= len(data):
            kind, size = unpack('>BH', data, at)
            body, at = data[at + 3:at + 3 + size], at + 3 + size
            if kind == 0x16:
                *canvas, _, _, state, _, colours, count = unpack('>HHBHBBBB', body)
                if state & 0xC0:
                    self.palettes, self.objects, self.kept = {}, {}, 0
                place, shown = 11, []
                for _ in range(count):
                    number, _, flags, x, y = unpack('>HBBHH', body, place)
                    crop = unpack('>HHHH', body, place + 8) if flags & 0x80 else None
                    shown.append((number, x, y, crop))
                    place += 16 if crop else 8
            elif kind == 0x14:
                palette = self.palettes.setdefault(body[0], [(0, 0, 0, 0)] * 256)
                for i, y, cr, cb, alpha in struct.iter_unpack('5B', body[2:]):
                    palette[i] = rgba(y, cr, cb, alpha, canvas[1] > 576)
            elif kind == 0x15:
                number, _, part = unpack('>HBB', body)
                self.kept += len(body)
                if self.kept > MAX_KEPT:
                    self.objects, self.kept = {}, len(body)
                if part & 0x80:
                    self.objects[number] = (*unpack('>HH', body, 7), bytearray(body[11:]))
                else:
                    self.objects[number][2].extend(body[4:])
        pictures, room = [], MAX_PIXELS
        for number, x, y, crop in shown:
            if number not in self.objects or colours not in self.palettes:
                continue            # Reading started in the middle of an epoch.
            width, height, runs = self.objects[number]
            room -= checked(width, height)
            if room < 0:
                raise ValueError('more pictures than a screen holds')
            pixels = self.pixels(runs, width, width * height)
            if crop:
                left, top, wide, high = crop
                checked(wide, high)
                if left + wide > width or top + high > height:
                    raise ValueError('crop')
                pixels = b''.join(pixels[(top + i) * width + left:(top + i) * width + left + wide] for i in range(high))
                width, height = wide, high
            pictures.append((x, y, width, height, pixels, self.palettes[colours]))
        return canvas, pictures, None

    @staticmethod
    def pixels(runs, width, size):
        out, at = bytearray(), 0
        while at < len(runs) and len(out) < size:
            colour, at = runs[at], at + 1
            if colour:
                out.append(colour)
                continue
            flags, at = runs[at], at + 1
            length = flags & 0x3F
            if flags & 0x40:
                length, at = length << 8 | runs[at], at + 1
            if flags & 0x80:
                colour, at = runs[at], at + 1
            out.extend(bytes((colour,)) * length if length else bytes(-len(out) % width))
        return bytes(out[:size]).ljust(size, b'\0')


class Dvd:
    """DVD, VobSub. A packet says itself when its picture goes away."""
    def __call__(self, data, head):
        lines = dict(line.split(b':', 1) for line in head.splitlines() if b':' in line)
        wide, high = (int(n) for n in lines.get(b'size', b'720x576').split(b'x'))
        canvas = wide, high
        known = [int(c, 16) & 0xFFFFFF for c in lines.get(b'palette', b'').split(b',') if c.strip()]
        slots, alpha, box, fields, end = (0, 1, 2, 3), (0, 15, 15, 15), None, None, None
        at = unpack('>H', data, 2)[0]
        while True:
            date, following = unpack('>HH', data, at)
            i = at + 4
            while (order := data[i]) != 0xFF:
                i += 1
                if order == 2:
                    end = date * 1024 / 90000
                elif order in (3, 4):
                    values = data[i + 1] & 15, data[i + 1] >> 4, data[i] & 15, data[i] >> 4
                    slots, alpha = (values, alpha) if order == 3 else (slots, values)
                    i += 2
                elif order == 5:
                    a, b = int.from_bytes(data[i:i + 3], 'big'), int.from_bytes(data[i + 3:i + 6], 'big')
                    box = a >> 12, b >> 12, (a & 4095) - (a >> 12) + 1, (b & 4095) - (b >> 12) + 1
                    i += 6
                elif order == 6:
                    fields = unpack('>HH', data, i)
                    i += 4
                elif order > 6:
                    break
            if following <= at:
                break
            at = following
        if not box or not fields:
            return canvas, [], end
        x, y, width, height = box
        checked(width, height)
        rows = [b''] * height
        for field in (0, 1):
            nibble = fields[field] * 2
            for row in range(field, height, 2):
                line = bytearray()
                while len(line) < width:
                    value = length = 0
                    while value < 1 << 2 * length and length < 4:       # 1 to 4 nibbles: the leading zeros tell.
                        value = value << 4 | data[nibble >> 1] >> (0 if nibble & 1 else 4) & 15
                        nibble, length = nibble + 1, length + 1
                    line.extend(bytes((value & 3,)) * ((value >> 2) or width))
                rows[row] = bytes(line[:width])
                nibble += nibble & 1
        if len(known) == 16:
            colours = [known[s].to_bytes(3, 'big') for s in slots]
        else:
            colours = [bytes(3), b'\xff' * 3, bytes(3), b'\x80' * 3]
        return canvas, [(x, y, width, height, b''.join(rows), [(*c, a * 17) for c, a in zip(colours, alpha)])], end


class Dvb:
    """Broadcast (EN 300 743). Regions stay on the page until it changes."""
    DEFAULT = {2: [(0, 0, 0, 0), (255,) * 4, (0, 0, 0, 255), (127, 127, 127, 255)],
               4: [(*(255 * (i >> b & 1) if i < 8 else 127 * (i >> b & 1) for b in range(3)), 255 if i else 0)
                   for i in range(16)]}

    def __init__(self):
        self.regions, self.colours, self.page, self.canvas = {}, {}, {}, (720, 576)

    def __call__(self, data, head):
        at, timeout = 2 if data[:2] == b'\x20\0' else 0, None
        # The film names the page of this track and the one it shares with others. More may travel along.
        pages = unpack('>HH', head) if len(head) == 4 or head and len(head) % 5 == 0 else None
        while at + 6 <= len(data) and data[at] == 0x0F:
            kind, page, size = unpack('>BHH', data, at + 1)
            body, at = data[at + 6:at + 6 + size], at + 6 + size
            if pages and page not in pages:
                continue
            if kind == 0x14:
                self.canvas = [n + 1 for n in unpack('>HH', body, 1)]
            elif kind == 0x10:
                timeout = body[0]
                if body[1] & 0x0C:
                    self.regions, self.colours = {}, {}
                self.page = {i: (x, y) for i, _, x, y in struct.iter_unpack('>BBHH', body[2:])}
            elif kind == 0x11:
                number, flags, width, height, depth, clut, fill8, fill = unpack('>BBHHBBBB', body)
                depth = 1 << (depth >> 2 & 7)
                if depth not in (2, 4, 8):
                    raise ValueError('depth')
                old = self.regions.get(number)
                if flags & 8 or not old or old[:3] != [width, height, depth]:
                    back = fill8 if depth == 8 else fill >> 4 if depth == 4 else fill >> 2 & 3
                    old = [width, height, depth, clut, bytearray(bytes((back,)) * checked(width, height)), []]
                    self.regions[number] = old
                    if sum(len(region[4]) for region in self.regions.values()) > 2 * MAX_PIXELS:
                        self.regions = {}
                        raise ValueError('more regions than a screen holds')
                old[3], old[5], place = clut, [], 10
                while place + 6 <= len(body) and len(old[5]) < 256:
                    item, x, y = unpack('>HHH', body, place)
                    old[5].append((item, x & 4095, y & 4095))
                    place += 8 if x >> 14 in (1, 2) else 6
            elif kind == 0x12:
                self.palette(body)
            elif kind == 0x13:
                number, way, top, bottom = unpack('>HBHH', body)
                if way >> 2 & 3 == 0:
                    first = body[7:7 + top]
                    for region in self.regions.values():
                        for item, x, y in region[5]:
                            if item == number:
                                self.draw(region, x, y, first)
                                self.draw(region, x, y + 1, body[7 + top:7 + top + bottom] or first)
        pictures = []
        for number, (x, y) in self.page.items():
            if number in self.regions:
                width, height, depth, clut, pixels, _ = self.regions[number]
                palette = self.colours.get((clut, depth)) or self.DEFAULT.get(depth) or [(n, n, n, 255 if n else 0) for n in range(256)]
                pictures.append((x, y, width, height, bytes(pixels), palette))
        return self.canvas, pictures, timeout

    def palette(self, body):
        at = 2
        while at + 4 <= len(body):
            entry, flags = body[at], body[at + 1]
            if flags & 1:
                y, cr, cb, clear = body[at + 2:at + 6]
            else:
                value = unpack('>H', body, at + 2)[0]
                y, cr, cb, clear = value >> 8 & 0xFC, value >> 2 & 0xF0, value << 2 & 0xF0, (value & 3) * 85
            at += 6 if flags & 1 else 4
            colour = rgba(y, cr, cb, 255 - clear, self.canvas[1] > 576) if y else (0, 0, 0, 0)
            for bit, depth in ((0x80, 2), (0x40, 4), (0x20, 8)):
                if flags & bit and entry < 1 << depth:
                    self.colours.setdefault((body[0], depth), [(0, 0, 0, 0)] * (1 << depth))[entry] = colour

    @staticmethod
    def draw(region, left, y, data):
        width, height, depth, _, pixels, _ = region
        at, end, data = 0, len(data) * 8, data + b'\0'
        maps = {(2, 4): (0, 7, 8, 15), (2, 8): (0, 0x77, 0x88, 0xFF), (4, 8): [n * 17 for n in range(16)]}
        x = left

        def take(n):
            nonlocal at
            at += n
            if at > end:
                raise IndexError
            return int.from_bytes(data[at - n >> 3:(at - n >> 3) + 2], 'big') >> 16 - (at - n & 7) - n & (1 << n) - 1

        def runs(size):
            while True:
                if value := take(size):
                    yield 1, value
                elif size == 2:
                    if take(1):
                        length = take(3) + 3
                        yield length, take(2)
                    elif take(1):
                        yield 1, 0
                    elif (code := take(2)) == 1:
                        yield 2, 0
                    elif code:
                        length = take(4) + 12 if code == 2 else take(8) + 29
                        yield length, take(2)
                    else:
                        return
                elif size == 4:
                    if not take(1):
                        if not (length := take(3)):
                            return
                        yield length + 2, 0
                    elif not take(1):
                        length = take(2) + 4
                        yield length, take(4)
                    elif (code := take(2)) < 2:
                        yield code + 1, 0
                    else:
                        length = take(4) + 9 if code == 2 else take(8) + 25
                        yield length, take(4)
                else:
                    coloured, length = take(1), take(7)
                    if not coloured and not length:
                        return
                    yield length, take(8) if coloured else 0

        while at + 8 <= end:
            kind = take(8)
            if kind == 0xF0:
                x, y = left, y + 2
            elif kind in (0x10, 0x11, 0x12):
                size = 2 << kind - 0x10
                if size > depth:
                    return
                for length, value in runs(size):
                    if size < depth:
                        value = maps[size, depth][value]
                    stop = min(x + length, width)
                    if y < height and x < stop:
                        pixels[y * width + x:y * width + stop] = bytes((value,)) * (stop - x)
                    x += length
                at = at + 7 & ~7
            elif kind in (0x20, 0x21, 0x22):
                key, size, count = {0x20: ((2, 4), 4, 4), 0x21: ((2, 8), 8, 4), 0x22: ((4, 8), 8, 16)}[kind]
                maps[key] = [take(size) for _ in range(count)]


NO_TIME = b'N/A', b'-9223372036854775808'
DECODERS = {'hdmv_pgs_subtitle': Pgs, 'dvd_subtitle': Dvd, 'dvb_subtitle': Dvb}


def packets(command, codec, track):
    """(start, length, codec header, data) of each packet: framecrc lists them, data holds their bytes."""
    inner, outer = os.pipe()
    copy = ['-map', f'0:s:{track}', '-c:s', 'copy', '-flush_packets', '1', '-bsf:s']
    # A transport stream has the parts of a picture in packets of their own. setts: the data muxer drops a packet
    # whose clock runs backwards, and then the sizes of framecrc no longer fit.
    filters = 'pgs_frame_merge,dump_extra=freq=all' if codec == 'hdmv_pgs_subtitle' else 'dump_extra=freq=all'
    proc = subprocess.Popen([command[0], '-copyts', *command[1:], *copy, filters, '-f', 'framecrc', 'pipe:1',
                             *copy, filters + ',setts=ts=N', '-f', 'data', f'pipe:{outer}'],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, pass_fds=[outer])
    os.close(outer)
    unit, head = 0, 0
    try:
        with os.fdopen(inner, 'rb') as body, proc.stdout:
            for line in proc.stdout:
                if line.startswith(b'#tb'):
                    top, bottom = line.split()[-1].split(b'/')
                    unit = int(top) / int(bottom)
                elif line.startswith(b'#extradata'):
                    head = int(line.split(b':')[1].split(b',')[0])
                elif not line.startswith(b'#'):
                    _, _, start, length, size = line.split(b',')[:5]
                    data = body.read(min(int(size), MAX_PACKET))
                    for left in range(int(size) - MAX_PACKET, 0, -MAX_PACKET):
                        body.read(min(left, MAX_PACKET))
                        data = b''
                    if start.strip() not in NO_TIME:
                        yield int(start) * unit, int(length) * unit, data[:head], data[head:]
        code = proc.wait()
    finally:
        if proc.poll() is None:     # Nobody reads any more. It would wait for the rest of a film that still arrives.
            proc.kill()
            proc.wait()
    if code:
        raise SystemExit(1)


def stamp(seconds):
    ms = round(seconds * 1000)
    return f'{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02}.{ms % 1000:03}'


def too_long(*_):
    raise TimeoutError


def main(codec, track, begin, output, *command):
    decode, held, written = DECODERS[codec](), None, 0
    signal.signal(signal.SIGPROF, too_long)
    with open(output, 'wb', buffering=0) as out, closing(packets(command, codec, track)) as film:
        def put(start, end, texts):
            page = ''.join(f'{stamp(start)} --> {stamp(end)}\n{t}\n\n' for t in texts if start >= 0 and end > start)
            return out.write(page.encode()) if page else 0      # At once: cues of one start are read together.

        out.write(b'WEBVTT\n\n')
        for start, length, head, data in film:
            start -= float(begin)
            if held:
                since, limit, texts = held
                written, held = written + put(since, min(limit or start, start), texts), None
            if written > MAX_FILE or time.process_time() > FILM_SECONDS:
                break
            texts, room = [], MAX_CUE - 100
            try:
                signal.setitimer(signal.ITIMER_PROF, PACKET_SECONDS)
                try:
                    canvas, pictures, end = decode(data, head)
                    for picture in pictures:
                        text = cue(*picture, canvas) or ''
                        room -= len(text)
                        if text and room >= 0:
                            texts.append(text)
                finally:
                    signal.setitimer(signal.ITIMER_PROF, 0)
            except (IndexError, KeyError, ValueError, TimeoutError, struct.error):
                continue            # A damaged picture must not cost the ones after it.
            end = end or length
            limit = start + end if 0 < end < 60 else None
            if texts and limit and codec == 'dvd_subtitle':
                written += put(start, limit, texts)     # It is known now, without waiting for the next one.
            elif texts:
                held = start, limit, texts
        if held:
            put(held[0], held[1] or held[0] + UNKNOWN_SECONDS, held[2])


if __name__ == '__main__':
    main(*sys.argv[1:])
