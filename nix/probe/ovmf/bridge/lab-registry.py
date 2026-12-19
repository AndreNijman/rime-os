#!/usr/bin/env python3
"""lab-registry.py: the sunset lab's registry for a payload built from this tree (sunset.sh step payload).

  pack PAYLOAD_DIR LAYOUT_DIR   the payload's five files as an OCI artifact, laid out as the release pushes it
                                (nix-release.yml, job payload: one layer per file, titled by its name, artifact type
                                application/vnd.rimeos.bridge-payload.v1); prints the manifest's digest
  serve LAYOUT_DIR --cert C --key K [--port P] [--log FILE] [--image REPO:TAG=OCI_LAYOUT]
                                the OCI distribution API's two reads (manifests/<digest>, blobs/<digest>, with
                                Range) over TLS on 127.0.0.1, anonymous, every request logged one line each.
                                --image also serves an OCI image layout as REPO, its one manifest by TAG and by
                                digest: the bootc image the lab disks were deployed from, so the guest's
                                `bootc upgrade --check` against its origin (10.0.2.2:PORT/REPO:TAG) has an answer:
                                the image it runs, nothing newer

The guest reaches it as 10.0.2.2:PORT (QEMU's user-mode network: the address of the host's loopback, here the lab
container's), so the gate names the payload as 10.0.2.2:PORT/rime-os-nixos-payload@sha256:<digest> and the move's own
download code (rime-nixos-move's Registry, unchanged) fetches it over TLS. The guest trusts the lab CA that signed the
certificate because the lab layer adds it to the image's CA bundle. The log is how the matrix tells whether the
registry was asked at all (the per-machine gate: an unlisted machine must not ask).
"""
import argparse
import hashlib
import http.server
import json
import os
import re
import shutil
import ssl
import sys
import threading

FILES = ("manifest.json", "manifest.json.sig", "store.tar.zst", "registration", "preview.tar")
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
EMPTY = b"{}"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def put(layout, data=None, src=None):
    d = hashlib.sha256(data).hexdigest() if data is not None else sha256(src)
    dst = os.path.join(layout, "blobs", "sha256", d)
    if not os.path.exists(dst):
        if data is not None:
            with open(dst, "wb") as f:
                f.write(data)
        else:
            try:
                os.link(src, dst)
            except OSError:
                shutil.copyfile(src, dst)
    return "sha256:" + d, (len(data) if data is not None else os.path.getsize(src))


def pack(a):
    os.makedirs(os.path.join(a.layout, "blobs", "sha256"), exist_ok=True)
    layers = []
    for name in FILES:
        d, size = put(a.layout, src=os.path.join(a.payload, name))
        layers.append({"mediaType": "application/octet-stream", "digest": d, "size": size,
                       "annotations": {"org.opencontainers.image.title": name}})
    cd, cs = put(a.layout, data=EMPTY)
    man = {"schemaVersion": 2, "mediaType": MANIFEST, "artifactType": "application/vnd.rimeos.bridge-payload.v1",
           "config": {"mediaType": "application/vnd.oci.empty.v1+json", "digest": cd, "size": cs},
           "layers": layers}
    raw = json.dumps(man, indent=2).encode()
    md, ms = put(a.layout, data=raw)
    with open(os.path.join(a.layout, "index.json"), "w") as f:
        json.dump({"schemaVersion": 2, "manifests": [{"mediaType": MANIFEST, "digest": md, "size": ms}]}, f)
    print(md)


ROUTE = re.compile(r"^/v2/(?P<repo>[a-z0-9]+(?:[._/-][a-z0-9]+)*)/(?P<kind>manifests|blobs)/(?P<d>sha256:[0-9a-f]{64})$")
TAG_ROUTE = re.compile(r"^/v2/(?P<repo>[a-z0-9]+(?:[._/-][a-z0-9]+)*)/manifests/(?P<tag>[A-Za-z0-9_][A-Za-z0-9._-]{0,127})$")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    layout = None
    image = None     # (repo, tag, layout dir, manifest digest, manifest media type)
    logf = None
    lock = threading.Lock()

    def log_message(self, fmt, *args):
        pass

    def note(self, status, extra=""):
        with self.lock:
            self.logf.write(f"{self.command} {self.path} range={self.headers.get('Range') or '-'} {status}{extra}\n")
            self.logf.flush()

    def fail(self, status):
        self.note(status)
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self.serve(body=False)

    def do_GET(self):
        self.serve(body=True)

    def serve(self, body):
        if self.path in ("/v2/", "/v2"):
            self.note(200)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            if body:
                self.wfile.write(b"{}")
            return
        m = ROUTE.match(self.path)
        t = TAG_ROUTE.match(self.path) if not m else None
        im = self.image
        if t and im and (t.group("repo"), t.group("tag")) == (im[0], im[1]):
            digest, kind, layout, mtype = im[3], "manifests", im[2], im[4]
        elif m and im and m.group("repo") == im[0]:
            digest, kind, layout = m.group("d"), m.group("kind"), im[2]
            mtype = im[4] if digest == im[3] else MANIFEST
        elif m:
            digest, kind, layout, mtype = m.group("d"), m.group("kind"), self.layout, MANIFEST
        else:
            return self.fail(404)
        path = os.path.join(layout, "blobs", "sha256", digest.split(":", 1)[1])
        if not os.path.isfile(path):
            return self.fail(404)
        size = os.path.getsize(path)
        start, end, status = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng:
            r = re.match(r"^bytes=(\d+)-(\d*)$", rng)
            if not r or int(r.group(1)) >= size:
                self.note(416)
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start = int(r.group(1))
            end = min(int(r.group(2)), size - 1) if r.group(2) else size - 1
            status = 206
        self.note(status, f" bytes={start}-{end}/{size}")
        self.send_response(status)
        self.send_header("Content-Type", mtype if kind == "manifests" else "application/octet-stream")
        self.send_header("Docker-Content-Digest", digest)
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if not body:
            return
        left = end - start + 1
        try:
            with open(path, "rb") as f:
                f.seek(start)
                while left:
                    b = f.read(min(left, 1 << 20))
                    if not b:
                        break
                    self.wfile.write(b)
                    left -= len(b)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass   # the guest's power was cut mid-download (the cut scenarios): it resumes with a Range next time


def image_arg(v):
    m = re.match(r"^([a-z0-9]+(?:[._/-][a-z0-9]+)*):([A-Za-z0-9_][A-Za-z0-9._-]{0,127})=(.+)$", v)
    if not m:
        raise argparse.ArgumentTypeError(f"--image REPO:TAG=OCI_LAYOUT, not {v!r}")
    with open(os.path.join(m.group(3), "index.json")) as f:
        mans = json.load(f)["manifests"]
    if len(mans) != 1:
        raise argparse.ArgumentTypeError(f"{m.group(3)}: {len(mans)} manifests in index.json, want one")
    return (m.group(1), m.group(2), m.group(3), mans[0]["digest"], mans[0].get("mediaType") or MANIFEST)


def serve(a):
    Handler.layout = a.layout
    Handler.image = a.image
    Handler.logf = open(a.log, "a") if a.log else sys.stdout
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(a.cert, a.key)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    srv.daemon_threads = True
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    print(f"lab-registry: https://127.0.0.1:{a.port} serving {a.layout}", flush=True)
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack")
    p.add_argument("payload")
    p.add_argument("layout")
    s = sub.add_parser("serve")
    s.add_argument("layout")
    s.add_argument("--cert", required=True)
    s.add_argument("--key", required=True)
    s.add_argument("--port", type=int, default=5000)
    s.add_argument("--log")
    s.add_argument("--image", type=image_arg)
    a = ap.parse_args()
    {"pack": pack, "serve": serve}[a.cmd](a)


if __name__ == "__main__":
    main()
