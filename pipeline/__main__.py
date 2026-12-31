import argparse

from . import basemap, build, classify, cms, dates, geocode, ilsos, licenses, scrape, storage
from .region import Region

STEPS = ["fetch", "geocode", "scrape", "classify", "build"]
EXTRA = ["push", "pull", "serve", "ilsos", "basemap", "licenses", "dates"]


def serve(port: int) -> None:
    import functools
    import os
    import re
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    from . import paths

    web = str(paths.ROOT / "web")

    class Handler(SimpleHTTPRequestHandler):
        def translate_path(self, path):
            p = super().translate_path(path)
            rel = p[len(web):] if p.startswith(web) else p
            if rel.startswith("/data/"):
                return str(paths.OUT / rel.lstrip("/"))
            if rel.startswith("/basemap/"):
                return str(paths.OUT / "_basemap" / rel[len("/basemap/"):])
            return p

        def do_GET(self):
            # PMTiles reads require HTTP Range requests, which SimpleHTTPRequestHandler lacks.
            m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
            f = self.translate_path(self.path.split("?")[0])
            if not m or not (m.group(1) or m.group(2)) or not os.path.isfile(f):
                return super().do_GET()
            size = os.path.getsize(f)
            if not size:
                return super().do_GET()
            start = int(m.group(1)) if m.group(1) else max(size - int(m.group(2)), 0)
            end = min(int(m.group(2)) if m.group(1) and m.group(2) else size - 1, size - 1)
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                return self.end_headers()
            self.send_response(206)
            for k, v in (("Content-Type", self.guess_type(f)), ("Content-Range", f"bytes {start}-{end}/{size}"),
                         ("Content-Length", str(end - start + 1)), ("Accept-Ranges", "bytes")):
                self.send_header(k, v)
            self.end_headers()
            with open(f, "rb") as fh:
                fh.seek(start)
                self.wfile.write(fh.read(end - start + 1))

    print(f"http://localhost:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Handler, directory=web)).serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(prog="pipeline", description="PE Tracker data pipeline")
    parser.add_argument("steps", nargs="+", choices=[*STEPS, *EXTRA, "all"])
    parser.add_argument("--region", default="il", help="region config in config/regions/ (default: il)")
    parser.add_argument("--force", action="store_true", help="re-download source data")
    parser.add_argument("--limit", type=int, default=100, help="scrape: max sites (split across dentists/vets); 0 = all")
    parser.add_argument("--render", action="store_true", help="scrape: re-fetch JavaScript-rendered sites in a headless browser")
    parser.add_argument("--all-ilsos", action="store_true", help="ilsos: download every file, not just the six used for ownership")
    parser.add_argument("--port", type=int, default=8080, help="port for `serve`")
    args = parser.parse_args()

    region = Region.load(args.region)
    dispatch = {
        "fetch": lambda: cms.run(region, force=args.force),
        "geocode": lambda: geocode.run(region),
        "scrape": lambda: scrape.run(region, limit=args.limit, render=args.render),
        "classify": lambda: classify.run(region),
        "build": lambda: build.run(region),
        "push": storage.push,
        "pull": storage.pull,
        "basemap": lambda: basemap.run(force=args.force),
        "licenses": lambda: licenses.fetch(force=args.force),
        "dates": dates.run,
        "ilsos": lambda: ilsos.download(everything=args.all_ilsos, force=args.force),
        "serve": lambda: serve(args.port),
    }
    for step in (STEPS if "all" in args.steps else args.steps):
        print(f"== {step}", flush=True)
        dispatch[step]()


if __name__ == "__main__":
    main()
