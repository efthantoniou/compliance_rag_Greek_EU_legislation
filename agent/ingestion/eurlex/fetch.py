"""Download the Greek text of an act from the Publications Office (Cellar),
by CELEX id, caching every answer on disk (gzipped, about 5x smaller) so
reruns skip the network."""

import gzip
import re
import threading
import time
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from agent.ingestion.eurlex.http import request
from agent.ingestion.eurlex.pdf import extract as extract_pdf

CELEX_URL = "http://publications.europa.eu/resource/celex/{celex_id}"
DEFAULT_CACHE_DIR = Path("data/eurlex_cache")

# Acts from 2005 on are published as XHTML; older ones only as HTML. Asking
# for the likely format first saves a wasted 404 per act.
_FORMATS = ("application/xhtml+xml", "text/html")
_XHTML_FROM_YEAR = 2005


def _formats(celex_id: str) -> tuple[str, ...]:
    year = celex_id[1:5]
    if year.isdigit() and int(year) < _XHTML_FROM_YEAR:
        return _FORMATS[::-1]
    return _FORMATS


THROTTLE_STATUSES = {429, 503}
MAX_DELAY = 2.0


_CHOICE = re.compile(
    r'<li title="item"><a href="([^"]+)".*?id="streamOrder">(\d+)<', re.DOTALL
)


def _first_choice(body: str) -> str:
    """URL of the lowest-ordered item in a 300 Multiple Choices answer."""
    choices = [(int(order), url) for url, order in _CHOICE.findall(body)]
    if not choices:
        raise httpx.HTTPError("300 Multiple Choices without items")
    return min(choices)[1]


@dataclass
class PrefetchResult:
    cached: int = 0  # answered from disk (text or a remembered "missing")
    fetched: int = 0  # downloaded now
    missing: list[str] = field(default_factory=list)  # no Greek text published
    failed: list[str] = field(default_factory=list)  # errors; a rerun retries them


class Fetcher:
    def __init__(
        self,
        cache_dir: Path = DEFAULT_CACHE_DIR,
        client: httpx.Client | None = None,
        delay: float = 0.1,
    ):
        self.cache_dir = cache_dir
        # httpx.Client is thread-safe; the pool lets prefetch's workers share it.
        self.client = client or httpx.Client(
            timeout=120,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=8),
        )
        # Minimum gap between request starts across all threads, to stay polite.
        self.delay = delay
        self._next_slot = 0.0
        self._lock = threading.Lock()

    def is_cached(self, celex_id: str) -> bool:
        return any(
            (self.cache_dir / f"{celex_id}{suffix}").exists()
            for suffix in (".html.gz", ".html", ".missing")
        )

    def forget_missing(self, celex_ids: list[str], older_than_days: float) -> list[str]:
        """Drop the "no Greek text" marker of the given acts when it is older
        than `older_than_days`, so the next fetch asks again. EUR-Lex lists new
        acts before every language version is published; without this, a
        marker set in that window would hide the act for good. PDF markers
        (eurlex-pdf) are left alone."""
        cutoff = time.time() - older_than_days * 86400
        forgotten = []
        for celex_id in celex_ids:
            marker = self.cache_dir / f"{celex_id}.missing"
            if marker.exists() and marker.stat().st_mtime < cutoff:
                marker.unlink()
                forgotten.append(celex_id)
        return forgotten

    def prefetch(self, celex_ids: list[str], workers: int = 4) -> PrefetchResult:
        """Download every act not yet on disk, `workers` at a time. Errors are
        collected, not raised, so one bad act never stops a long download."""
        result = PrefetchResult()
        todo = []
        for celex_id in celex_ids:
            if self.is_cached(celex_id):
                result.cached += 1
            else:
                todo.append(celex_id)

        def fetch(celex_id: str) -> tuple[str, str]:
            try:
                html = self.greek_html(celex_id)
            except (httpx.HTTPError, OSError):
                return celex_id, "failed"
            return celex_id, "missing" if html is None else "fetched"

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for celex_id, outcome in pool.map(fetch, todo):
                if outcome == "fetched":
                    result.fetched += 1
                else:
                    getattr(result, outcome).append(celex_id)
        return result

    def pdf_text(self, celex_id: str) -> str | None:
        """Raw text extracted from the act's Greek PDF by `fetch_pdfs`, or None
        when there is none (or it has not been fetched)."""
        cached = self.cache_dir / f"{celex_id}.pdf.txt.gz"
        if cached.exists():
            return gzip.decompress(cached.read_bytes()).decode("utf-8")
        return None

    def has_pdf_answer(self, celex_id: str) -> bool:
        return any(
            (self.cache_dir / f"{celex_id}{suffix}").exists()
            for suffix in (".pdf.txt.gz", ".pdf.missing")
        )

    def html_missing_ids(self, prefix: str = "") -> list[str]:
        """Acts with no Greek HTML whose PDF has not been looked for yet."""
        ids = (
            path.name.removesuffix(".missing")
            for path in self.cache_dir.glob(f"{prefix}*.missing")
            if not path.name.endswith(".pdf.missing")
        )
        return sorted(i for i in ids if not self.has_pdf_answer(i))

    def fetch_pdfs(
        self, items: dict[str, list[str]], workers: int = 4, parsers: int = 4
    ) -> PrefetchResult:
        """Download each act's PDF items (from `greek_pdf_items`), extract their
        text and cache it. Acts with no items are remembered as having no PDF.
        Extraction is CPU-bound, so with parsers > 1 it runs in processes."""
        result = PrefetchResult()
        todo = {}
        for celex_id, urls in items.items():
            if urls:
                todo[celex_id] = urls
            else:
                (self.cache_dir / f"{celex_id}.pdf.missing").touch()
                result.missing.append(celex_id)

        def fetch(celex_id: str, pool: Executor | None) -> tuple[str, bool]:
            try:
                texts = []
                for url in todo[celex_id]:
                    response = self._paced_get(url, {})
                    response.raise_for_status()
                    if pool is None:
                        texts.append(extract_pdf(response.content))
                    else:
                        texts.append(pool.submit(extract_pdf, response.content).result())
            except Exception:  # network, HTTP or a PDF pdfminer cannot read
                return celex_id, False
            self._write_gz(self.cache_dir / f"{celex_id}.pdf.txt.gz", "\n\n".join(texts))
            return celex_id, True

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        pool = ProcessPoolExecutor(parsers) if parsers > 1 else None
        try:
            with ThreadPoolExecutor(max_workers=workers) as threads:
                for celex_id, ok in threads.map(lambda c: fetch(c, pool), todo):
                    if ok:
                        result.fetched += 1
                    else:
                        result.failed.append(celex_id)
        finally:
            if pool is not None:
                pool.shutdown()
        return result

    @staticmethod
    def _write_gz(path: Path, text: str) -> None:
        # Write then rename, so an interrupted run never leaves a truncated
        # .gz that would break the next one.
        partial = path.with_suffix(".gz.partial")
        partial.write_bytes(gzip.compress(text.encode("utf-8")))
        partial.replace(path)

    def greek_html(self, celex_id: str) -> str | None:
        """The act's Greek HTML, or None when no Greek text is published."""
        cached = self.cache_dir / f"{celex_id}.html.gz"
        # Plain .html is how the cache stored pages before compression; still read.
        legacy = self.cache_dir / f"{celex_id}.html"
        missing = self.cache_dir / f"{celex_id}.missing"
        if cached.exists():
            return gzip.decompress(cached.read_bytes()).decode("utf-8")
        if legacy.exists():
            return legacy.read_text(encoding="utf-8")
        if missing.exists():
            return None
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        for accept in _formats(celex_id):
            response = self._get(celex_id, accept)
            if response.status_code in (404, 406):
                continue
            if response.status_code == 300:
                # The text is split over several documents (an act plus an
                # attached agreement, say). The first is the act itself;
                # the rest are annex-like and left out, as MultiEURLEX does.
                response = self._paced_get(
                    _first_choice(response.text),
                    {"Accept": accept, "Accept-Language": "ell"},
                )
            response.raise_for_status()
            self._write_gz(cached, response.text)
            return response.text
        missing.touch()
        return None

    def _get(self, celex_id: str, accept: str) -> httpx.Response:
        return self._paced_get(
            CELEX_URL.format(celex_id=celex_id),
            {"Accept": accept, "Accept-Language": "ell"},
        )

    def _paced_get(self, url: str, headers: dict[str, str]) -> httpx.Response:
        with self._lock:
            now = time.monotonic()
            wait = self._next_slot - now
            self._next_slot = max(now, self._next_slot) + self.delay
        if wait > 0:
            time.sleep(wait)
        return request(self.client, "GET", url, headers=headers, on_retry=self._slow_down)

    def _slow_down(self, status: int) -> None:
        """The server is pushing back: widen the gap for every worker. It
        stays wider for the rest of the run."""
        if status in THROTTLE_STATUSES:
            with self._lock:
                self.delay = min(MAX_DELAY, max(self.delay * 2, 0.1))
