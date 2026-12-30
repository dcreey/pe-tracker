import argparse

from . import basemap, build, classify, cms, dates, geocode, ilsos, licenses, scrape, storage
from .region import Region

# fetch/geocode/classify/build work on one region config (config/regions/*.yaml); push/pull
# sync the whole data tree with GCS.
STEPS = ["fetch", "geocode", "scrape", "classify", "build"]
EXTRA = ["push", "pull", "serve", "ilsos", "basemap", "licenses", "dates"]


def serve(port: int) -> None:
    """Local preview: web/ at the root, data/out/data mounted at /data and data/out/_basemap at /basemap (as in
    the bucket). The map tiles are read with HTTP range requests, which Python's stock server lacks, so this
    handler answers them."""
    import functools
    import os
    import re
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    from . import paths

    class Handler(SimpleHTTPRequestHandler):
        def translate_path(self, path):
            p = super().translate_path(path)
            web = str(paths.ROOT / "web")
            rel = p[len(web):] if p.startswith(web) else p
            if rel.startswith("/data/"):
                return str(paths.OUT / rel.lstrip("/"))
            if rel.startswith("/basemap/"):
                return str(paths.OUT / "_basemap" / rel[len("/basemap/"):])
            return p

        def do_GET(self):
            m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
            f = self.translate_path(self.path.split("?")[0])
            if not m or not os.path.isfile(f):
                return super().do_GET()
            size = os.path.getsize(f)
            start = int(m.group(1)) if m.group(1) else max(size - int(m.group(2)), 0)
            end = min(int(m.group(2)) if m.group(1) and m.group(2) else size - 1, size - 1)
            self.send_response(206)
            self.send_header("Content-Type", self.guess_type(f))
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            with open(f, "rb") as fh:
                fh.seek(start)
                self.wfile.write(fh.read(end - start + 1))

    handler = functools.partial(Handler, directory=str(paths.ROOT / "web"))
    print(f"http://localhost:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), handler).serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(prog="pipeline", description="PE Tracker data pipeline")
    parser.add_argument("steps", nargs="+", choices=[*STEPS, *EXTRA, "all"])
    parser.add_argument("--region", default="il", help="region config in config/regions/ (default: il)")
    parser.add_argument("--force", action="store_true", help="re-download source data")
    parser.add_argument("--limit", type=int, default=100, help="scrape: max sites (split across dentists/vets); 0 = all")
    parser.add_argument("--render", action="store_true", help="scrape: re-fetch JavaScript-rendered sites in a headless browser")
    parser.add_argument("--all-ilsos", action="store_true", help="ilsos: download every file, not just the six used for ownership")
    parser.add_argument("--recheck-blank", action="store_true", help="scrape: confirm blank-looking sites in a headless browser")
    parser.add_argument("--port", type=int, default=8080, help="port for `serve`")
    args = parser.parse_args()

    steps = STEPS if "all" in args.steps else args.steps
    region = Region.load(args.region)
    for step in steps:
        print(f"== {step}", flush=True)
        if step == "fetch":
            cms.run(region, force=args.force)
        elif step == "geocode":
            geocode.run(region)
        elif step == "scrape":
            scrape.run(region, limit=args.limit, render=args.render)
        elif step == "classify":
            classify.run(region)
        elif step == "build":
            build.run(region)
        elif step == "push":
            storage.push()
        elif step == "pull":
            storage.pull()
        elif step == "basemap":
            basemap.run(force=args.force)
        elif step == "licenses":
            licenses.fetch(force=args.force)
        elif step == "dates":
            dates.run()
        elif step == "ilsos":
            ilsos.download(everything=args.all_ilsos, force=args.force)
        elif step == "serve":
            serve(args.port)


if __name__ == "__main__":
    main()
