import argparse
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Set, Deque, Tuple
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


DEFAULT_EXTENSIONS = ("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "zip")


def _build_session(timeout: int = 30, retries: int = 3, backoff: float = 0.5) -> requests.Session:
	session = requests.Session()
	retry = Retry(
		total=retries,
		read=retries,
		connect=retries,
		backoff_factor=backoff,
		status_forcelist=(429, 500, 502, 503, 504),
		allowed_methods=("GET",),
		raise_on_status=False,
	)
	adapter = HTTPAdapter(max_retries=retry, pool_connections=10, pool_maxsize=10)
	session.mount("http://", adapter)
	session.mount("https://", adapter)
	session.headers.update(
		{
			"User-Agent": (
				"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
				"AppleWebKit/537.36 (KHTML, like Gecko) "
				"Chrome/120.0.0.0 Safari/537.36"
			)
		}
	)
	# store timeout in session for convenience
	session.request_timeout = timeout  # type: ignore[attr-defined]
	return session


def fetch_html(url: str, session: Optional[requests.Session] = None) -> str:
	sess = session or _build_session()
	resp = sess.get(url, timeout=getattr(sess, "request_timeout", 30))
	resp.raise_for_status()
	return resp.text


def _normalize_extensions(extensions: Optional[Sequence[str]]) -> Set[str]:
	exts = extensions or DEFAULT_EXTENSIONS
	return {e.lower().lstrip(".") for e in exts}


def extract_document_links(html: str, base_url: str, extensions: Optional[Sequence[str]] = None) -> List[str]:
	exts = _normalize_extensions(extensions)
	soup = BeautifulSoup(html, "lxml")

	hrefs: List[str] = []
	for a in soup.find_all("a", href=True):
		href = a.get("href").strip()
		if not href:
			continue
		# Resolve relative URLs
		abs_url = urljoin(base_url, href)
		parsed = urlparse(abs_url)
		if parsed.scheme not in {"http", "https"}:
			continue
		# Check extension
		path = parsed.path.lower()
		if any(path.endswith(f".{ext}") for ext in exts):
			hrefs.append(abs_url)

	# Deduplicate while preserving order
	seen: Set[str] = set()
	unique: List[str] = []
	for u in hrefs:
		if u not in seen:
			seen.add(u)
			unique.append(u)
	return unique


def _sanitize_filename(name: str) -> str:
	# Remove characters not allowed in Windows filenames
	return re.sub(r"[\\/:*?\"<>|]+", "_", name)


def _filename_from_url(url: str) -> str:
	path = urlparse(url).path
	name = os.path.basename(path) or "download"
	return _sanitize_filename(name)


def download_file(url: str, out_dir: str, session: Optional[requests.Session] = None, overwrite: bool = False) -> str:
	os.makedirs(out_dir, exist_ok=True)
	sess = session or _build_session()
	filename = _filename_from_url(url)
	dest = os.path.join(out_dir, filename)

	if not overwrite and os.path.exists(dest):
		return dest

	with sess.get(url, stream=True, timeout=getattr(sess, "request_timeout", 30)) as r:
		r.raise_for_status()
		tmp = dest + ".part"
		with open(tmp, "wb") as f:
			for chunk in r.iter_content(chunk_size=1024 * 64):
				if chunk:
					f.write(chunk)
		os.replace(tmp, dest)
	return dest


@dataclass
class CrawlResult:
	page_url: str
	found_links: List[str]
	downloaded: List[str]


def crawl_documents(
	page_url: str,
	out_dir: str = "downloads",
	extensions: Optional[Sequence[str]] = None,
	same_domain_only: bool = True,
	delay_sec: float = 0.0,
	max_files: Optional[int] = None,
	depth: int = 0,
) -> CrawlResult:
	session = _build_session()
	base_host = urlparse(page_url).hostname

	# BFS crawl up to given depth, collecting document links
	seen_pages: Set[str] = set()
	queue: Deque[Tuple[str, int]]
	try:
		from collections import deque
	except Exception:
		# Fallback in unlikely case
		deque = list  # type: ignore
	queue = deque([(page_url, 0)])  # type: ignore

	all_doc_links: List[str] = []

	while queue:
		current_url, d = queue.popleft()  # type: ignore[attr-defined]
		if current_url in seen_pages:
			continue
		seen_pages.add(current_url)
		try:
			html = fetch_html(current_url, session=session)
		except Exception as e:
			print(f"Failed to fetch {current_url}: {e}", file=sys.stderr)
			continue

		# Collect document links from this page
		doc_links = extract_document_links(html, current_url, extensions)
		if same_domain_only:
			doc_links = [u for u in doc_links if urlparse(u).hostname == base_host]
		for u in doc_links:
			if u not in all_doc_links:
				all_doc_links.append(u)

		# Enqueue child pages if depth allows
		if d < depth:
			soup = BeautifulSoup(html, "lxml")
			for a in soup.find_all("a", href=True):
				href = a.get("href").strip()
				if not href:
					continue
				child = urljoin(current_url, href)
				p = urlparse(child)
				if p.scheme not in {"http", "https"}:
					continue
				if same_domain_only and p.hostname != base_host:
					continue
				# Heuristic: only follow likely HTML pages or links without extension
				path_lower = p.path.lower()
				if path_lower.endswith((".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".zip")):
					continue
				if any(path_lower.endswith(ext) for ext in (".jpg", ".png", ".gif", ".svg", ".css", ".js", ".json")):
					continue
				if child not in seen_pages:
					queue.append((child, d + 1))  # type: ignore[attr-defined]

	# Download up to max_files
	downloaded: List[str] = []
	for url in all_doc_links:
		if max_files is not None and len(downloaded) >= max_files:
			break
		try:
			path = download_file(url, out_dir, session=session)
			downloaded.append(path)
			if delay_sec > 0:
				time.sleep(delay_sec)
		except Exception as e:
			print(f"Failed to download {url}: {e}", file=sys.stderr)
			continue

	return CrawlResult(page_url=page_url, found_links=all_doc_links, downloaded=downloaded)


def main(argv: Optional[Sequence[str]] = None) -> int:
	parser = argparse.ArgumentParser(
		description="Fetch and download document links (PDF, DOCX, etc.) from a web page."
	)
	parser.add_argument(
		"--url",
		required=True,
		help="Page URL to crawl (e.g., https://pngrb.gov.in/eng-web/regulation-t4s.html)",
	)
	parser.add_argument(
		"--out",
		default="downloads",
		help="Output folder where documents will be saved (default: downloads)",
	)
	parser.add_argument(
		"--ext",
		nargs="*",
		default=list(DEFAULT_EXTENSIONS),
		help=f"File extensions to download (default: {', '.join(DEFAULT_EXTENSIONS)})",
	)
	parser.add_argument(
		"--all-domains",
		action="store_true",
		help="Allow downloads from any domain referenced by the page (default: only same domain)",
	)
	parser.add_argument(
		"--delay",
		type=float,
		default=0.0,
		help="Optional delay (seconds) between downloads",
	)
	parser.add_argument(
		"--max",
		type=int,
		default=None,
		help="Maximum number of files to download (default: no limit)",
	)
	parser.add_argument(
		"--depth",
		type=int,
		default=0,
		help="Follow internal links up to this depth to discover documents (default: 0)",
	)

	args = parser.parse_args(argv)

	result = crawl_documents(
		page_url=args.url,
		out_dir=args.out,
		extensions=args.ext,
		same_domain_only=not args.all_domains,
		delay_sec=args.delay,
	max_files=args.max,
	depth=args.depth,
	)

	print(f"Found {len(result.found_links)} document links on {result.page_url}")
	print(f"Downloaded {len(result.downloaded)} files to '{os.path.abspath(args.out)}'")
	for p in result.downloaded:
		print(f" - {p}")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())

