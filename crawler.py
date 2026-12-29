#!/usr/bin/env python3
"""skycrawl: a small multithreaded web crawler (standard library only)."""
import argparse
import csv
import gzip
import ipaddress
import os
import pickle
import queue
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import zlib
from html.parser import HTMLParser
from urllib.parse import unquote, urldefrag, urljoin, urlsplit, urlunsplit

USER_AGENT = "skycrawl/0.1"
MAX_BODY = 2 * 1024 * 1024


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.title, self.base = [], "", None
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"].strip())
        elif tag == "base" and attrs.get("href") and self.base is None:
            self.base = attrs["href"]
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


class Robots:
    """Per-host robots.txt cache with wildcard support."""

    def __init__(self, fetch):
        self.fetch = fetch
        self.cache = {}

    def rules(self, scheme, netloc):
        if netloc not in self.cache:
            rules = []
            try:
                _, _, body = self.fetch(f"{scheme}://{netloc}/robots.txt")
                applies = False
                for line in body.decode("utf-8", "replace").splitlines():
                    key, _, value = line.split("#")[0].partition(":")
                    key, value = key.strip().lower(), value.strip()
                    if key == "user-agent":
                        applies = value == "*" or value.lower() in USER_AGENT
                    elif key in ("allow", "disallow") and applies and value:
                        pattern = re.escape(value).replace(r"\*", ".*").replace(r"\$", "$")
                        rules.append((len(value), key == "allow", re.compile(pattern)))
            except (urllib.error.URLError, OSError, ValueError):
                pass
            self.cache[netloc] = sorted(rules, key=lambda r: r[0], reverse=True)
        return self.cache[netloc]

    def allowed(self, url):
        parts = urlsplit(url)
        for _, allow, pattern in self.rules(parts.scheme, parts.netloc):
            if pattern.match(parts.path or "/"):
                return allow
        return True


class RateLimiter:
    def __init__(self, delay):
        self.delay = delay
        self.next_slot = {}
        self.lock = threading.Lock()

    def wait(self, netloc):
        with self.lock:
            now = time.time()
            slot = max(now, self.next_slot.get(netloc, now))
            self.next_slot[netloc] = slot + self.delay
        time.sleep(max(0, slot - now))


def normalize(url):
    url, _ = urldefrag(url)
    p = urlsplit(url)
    path = re.sub(r"//+", "/", p.path) or "/"
    query = "&".join(sorted(set(p.query.split("&")))) if p.query else ""
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), path.rstrip("/") or "/", query, ""))


def is_public(host):
    try:
        ip = socket.gethostbyname(host)
    except OSError:
        return False
    addr = ipaddress.ip_address(ip)
    return not (addr.is_private or addr.is_loopback or addr.is_link_local)


class Crawler:
    def __init__(self, args):
        self.args = args
        self.domain = urlsplit(args.url).hostname
        self.todo = queue.Queue()
        self.seen = set()
        self.results = []
        self.limiter = RateLimiter(args.delay)
        self.robots = Robots(self.fetch)
        self.state_file = os.path.join(args.out, ".state")
        self.stop = threading.Event()

    def fetch(self, url, retries=2):
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate"})
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                body = res.read(MAX_BODY)
                encoding = res.headers.get("Content-Encoding", "")
                if encoding == "gzip":
                    body = gzip.decompress(body)
                elif encoding == "deflate":
                    body = zlib.decompress(body)
                return res.geturl(), res.headers, body
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and retries:
                time.sleep(int(e.headers.get("Retry-After", 1)))
                return self.fetch(url, retries - 1)
            raise

    def in_scope(self, url):
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            return False
        return p.hostname.endswith(self.domain)

    def enqueue(self, url, depth):
        url = normalize(url)
        if depth > self.args.depth or url in self.seen or not self.in_scope(url):
            return
        self.seen.add(url)
        self.todo.put((url, depth))

    def save_page(self, url, body):
        p = urlsplit(url)
        name = p.path.replace("../", "")
        name = unquote(name).lstrip("/") or "index.html"
        if name.endswith("/"):
            name += "index.html"
        path = os.path.join(self.args.out, p.hostname, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(body)

    def process(self, url, depth):
        parts = urlsplit(url)
        if not self.args.allow_private and not is_public(parts.hostname):
            return
        if not self.robots.allowed(url):
            return
        self.limiter.wait(parts.netloc)
        final_url, headers, body = self.fetch(url)
        self.save_page(final_url, body)
        title = ""
        if "html" in headers.get("Content-Type", ""):
            parser = LinkParser()
            parser.feed(body.decode(headers.get_content_charset() or "utf-8", "replace"))
            title = " ".join(parser.title.split())
            base = urljoin(final_url, parser.base or "")
            for link in parser.links:
                self.enqueue(urljoin(base, link), depth + 1)
        self.results.append((final_url, len(body), title))

    def worker(self):
        while not self.stop.is_set():
            try:
                url, depth = self.todo.get(timeout=0.5)
            except queue.Empty:
                continue
            if len(self.results) >= self.args.max_pages:
                self.todo.task_done()
                continue
            try:
                self.process(url, depth)
            except (urllib.error.URLError, OSError) as e:
                print(f"skip {url}: {e}")
            self.todo.task_done()

    def save_state(self):
        with self.todo.mutex:
            pending = list(self.todo.queue)
        with open(self.state_file, "wb") as f:
            pickle.dump({"seen": self.seen, "pending": pending}, f)

    def load_state(self):
        with open(self.state_file, "rb") as f:
            state = pickle.load(f)
        self.seen = state["seen"]
        for item in state["pending"]:
            self.todo.put(item)

    def run(self):
        os.makedirs(self.args.out, exist_ok=True)
        if self.args.resume and os.path.exists(self.state_file):
            self.load_state()
        self.enqueue(self.args.url, 0)
        threads = [threading.Thread(target=self.worker, daemon=True)
                   for _ in range(self.args.workers)]
        for t in threads:
            t.start()
        try:
            self.todo.join()
        finally:
            self.save_state()
            self.stop.set()
        self.write_report()

    def write_report(self):
        with open(os.path.join(self.args.out, "report.csv"), "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(("url", "bytes", "title"))
            writer.writerows(self.results)
        print(f"done: {len(self.results)} pages")


def main():
    ap = argparse.ArgumentParser(description="Small multithreaded web crawler")
    ap.add_argument("url")
    ap.add_argument("-o", "--out", default="crawl")
    ap.add_argument("-d", "--depth", type=int, default=3)
    ap.add_argument("-m", "--max-pages", type=int, default=200)
    ap.add_argument("-w", "--workers", type=int, default=8)
    ap.add_argument("--delay", type=float, default=0.5)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--allow-private", action="store_true", help="allow private/loopback hosts")
    Crawler(ap.parse_args()).run()


if __name__ == "__main__":
    main()
