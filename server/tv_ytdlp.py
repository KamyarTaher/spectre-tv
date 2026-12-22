"""Optional yt-dlp helper. One JSON question and answer per line.

The process stays resident between requests. Each extraction has its own session.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import select
import sys
import threading

IDLE = 3600


def main():
    sys.path.insert(0, sys.argv[1])
    out, sys.stdout = sys.stdout, sys.stderr      # Only answers go out.
    import yt_dlp
    writing = threading.Lock()

    def answer(line):
        ask = json.loads(line)
        reply = {'id': ask['id']}
        try:
            with yt_dlp.YoutubeDL({'quiet': True, 'no_warnings': True, 'noplaylist': True, 'skip_download': True, 'socket_timeout': 6,
                                   'logger': Silent(), **(ask.get('options') or {})}) as session:
                info = session.extract_info(ask['url'], download=False, process=not ask.get('flat'))
                if ask.get('flat'):
                    keep = ('id', 'title', 'duration', 'view_count')
                    reply['info'] = {'entries': [{k: e.get(k) for k in keep} for e in info.get('entries') or ()]}
                else:
                    keep = ('url', 'http_headers', 'protocol', 'filesize')
                    formats = info.get('requested_formats') or [info]
                    reply['info'] = {'duration': info.get('duration'), 'upload_date': info.get('upload_date'),
                                     'requested_formats': [{k: f.get(k) for k in keep} for f in formats]}
        except Exception as exc:
            reply['error'] = (str(exc) or type(exc).__name__)[:400]
        with writing:
            print(json.dumps(reply), file=out, flush=True)

    with ThreadPoolExecutor(4) as pool:
        while select.select([sys.stdin.buffer.raw], [], [], IDLE)[0]:
            line = sys.stdin.buffer.raw.readline()
            if not line:
                break
            pool.submit(answer, line)


class Silent:
    def debug(self, _):
        pass

    info = warning = error = debug


if __name__ == '__main__':
    main()
