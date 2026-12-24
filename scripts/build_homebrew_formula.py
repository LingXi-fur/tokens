#!/usr/bin/env python3
"""Reproducible, zero-network Homebrew formula generator for `ai-cli-tokens`.

Usage:
  python3 scripts/build_homebrew_formula.py \
      --version 0.6.0 \
      --url https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/ai_cli_tokens-0.6.0.tar.gz \
      --sha256 <64-hex> \
      --output Formula/ai-cli-tokens.rb

  python3 scripts/build_homebrew_formula.py \
      --version 0.6.0 \
      --url https://github.com/LingXi-fur/tokens/releases/download/v0.6.0/ai_cli_tokens-0.6.0.tar.gz \
      --sdist dist/ai_cli_tokens-0.6.0.tar.gz

  python3 scripts/build_homebrew_formula.py --check Formula/ai-cli-tokens.rb

Guarantees:
- Python stdlib only, zero network requests.
- Strictly validates semver version, HTTPS URL (no query/fragment/newlines),
  and 64-hex SHA256 (or computes SHA256 offline from a local `.tar.gz` sdist).
- Atomic file writes via temp file + `os.replace`.
- Offline `--check` validates class name, HTTPS URL, 64-hex SHA256,
  `virtualenv_install_with_resources`, `test do`, zero `/Users/` paths, and
  balanced Ruby block openers (`class`/`def`/`do`/etc.) vs `end`.
- Single-line errors on stderr with exit code 2.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import List, Optional, Sequence
from urllib.parse import urlsplit

FORMULA_CLASS = "AiCliTokens"
DEFAULT_DESC = "Private, local-first token analytics for AI coding CLIs"
DEFAULT_HOMEPAGE = "https://github.com/LingXi-fur/tokens"
DEFAULT_LICENSE = "MIT"
DEFAULT_PYTHON = "python@3.13"

_SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CLASS_RE = re.compile(r"^\s*class\s+AiCliTokens\s*<\s*Formula\s*$")
_URL_LINE_RE = re.compile(r'^\s*url\s+"([^"]*)"\s*$')
_HOMEPAGE_LINE_RE = re.compile(r'^\s*homepage\s+"([^"]*)"\s*$')
_SHA_LINE_RE = re.compile(r'^\s*sha256\s+"([^"]*)"\s*$')
_TEST_DO_RE = re.compile(r"^\s*test\s+do\b")
_OPENER_RE = re.compile(r"^\s*(?:class|module|def|if|unless|case|while|until|for|begin)\b")
_INLINE_DO_RE = re.compile(r"\bdo(?:\s*\|[^|]*\|)?\s*$")
_END_RE = re.compile(r"^\s*end\b")
_LOCAL_USER_PATH_RE = re.compile(r"/Users/|[A-Za-z]:\\Users\\")


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("_", "-")
        if encoding and encoding not in ("utf-8", "utf8"):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError, AttributeError):
                pass


def _has_control_or_newline(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _error(message: str) -> int:
    single = " ".join(str(message).splitlines()).strip()
    print(f"error: {single}", file=sys.stderr)
    return 2


def validate_version(version: str) -> str:
    if not isinstance(version, str) or _has_control_or_newline(version):
        raise ValueError("invalid --version: must be X.Y.Z semver")
    if not _SEMVER_RE.fullmatch(version):
        raise ValueError(f"invalid --version: {version!r}; expected X.Y.Z semver")
    return version


def validate_url(url: str) -> str:
    if not isinstance(url, str) or not url or _has_control_or_newline(url):
        raise ValueError("invalid --url: must be a single-line HTTPS URL")
    if any(ch.isspace() for ch in url) or '"' in url or "\\" in url:
        raise ValueError(f"invalid --url: {url!r}; unexpected whitespace or quote characters")
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        raise ValueError(f"invalid --url: {url!r}; scheme must be https")
    if not parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError(f"invalid --url: {url!r}; must have a valid host without credentials")
    if parsed.query or parsed.fragment or "?" in url or "#" in url:
        raise ValueError(f"invalid --url: {url!r}; query strings and fragments are not allowed")
    return url


def validate_sha256(digest: str) -> str:
    if not isinstance(digest, str) or _has_control_or_newline(digest):
        raise ValueError("invalid --sha256: expected 64 hexadecimal characters")
    normalized = digest.strip().lower()
    if not _SHA256_RE.fullmatch(normalized):
        raise ValueError(f"invalid --sha256: {digest!r}; expected 64 hexadecimal characters")
    return normalized


def validate_output_path(path_str: str) -> str:
    if path_str == "-":
        return "-"
    if not isinstance(path_str, str) or not path_str.strip() or _has_control_or_newline(path_str):
        raise ValueError(f"invalid --output: {path_str!r}")
    if path_str.endswith(("/", "\\")):
        raise ValueError(f"invalid --output: {path_str!r}; must be a file path")
    return path_str


def sha256_file(path_str: str) -> str:
    if not path_str or _has_control_or_newline(path_str):
        raise ValueError(f"invalid --sdist: {path_str!r}")
    path = Path(path_str)
    if not path.name.endswith(".tar.gz"):
        raise ValueError(f"invalid --sdist: {path_str!r}; expected a .tar.gz archive")
    if not path.is_file():
        raise ValueError(f"sdist file not found: {path_str!r}")
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def render_formula(
    *,
    version: str,
    url: str,
    sha256: str,
    desc: str = DEFAULT_DESC,
    homepage: str = DEFAULT_HOMEPAGE,
    license_id: str = DEFAULT_LICENSE,
    python_dep: str = DEFAULT_PYTHON,
) -> str:
    """Render a Homebrew Python formula string for `ai-cli-tokens`."""
    validate_version(version)
    validate_url(url)
    norm_sha = validate_sha256(sha256)
    validate_url(homepage)
    for label, val in (("desc", desc), ("license", license_id), ("python_dep", python_dep)):
        if not val or _has_control_or_newline(val) or '"' in val:
            raise ValueError(f"invalid {label}: {val!r}")

    return (
        f"class {FORMULA_CLASS} < Formula\n"
        f"  include Language::Python::Virtualenv\n"
        f"\n"
        f'  desc "{desc}"\n'
        f'  homepage "{homepage}"\n'
        f'  url "{url}"\n'
        f'  sha256 "{norm_sha}"\n'
        f'  license "{license_id}"\n'
        f"\n"
        f'  depends_on "{python_dep}"\n'
        f"\n"
        f"  def install\n"
        f"    virtualenv_install_with_resources\n"
        f"  end\n"
        f"\n"
        f"  test do\n"
        f'    assert_match version.to_s, shell_output("#{{bin}}/tokens --version")\n'
        f"  end\n"
        f"end\n"
    )


def _strip_comment(line: str) -> str:
    """Strip a Ruby line comment outside double-quoted strings."""
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == '"':
            in_double = not in_double
            continue
        if ch == "#" and not in_double:
            return line[:idx]
    return line


def check_formula(text: str) -> List[str]:
    """Validate a Homebrew formula offline. Returns a list of error strings."""
    errors: List[str] = []
    if _LOCAL_USER_PATH_RE.search(text):
        errors.append("formula must not contain local user directory paths (/Users/ or C:\\Users\\)")

    lines = text.splitlines()
    has_class = False
    has_virtualenv = False
    has_test_do = False
    urls: List[str] = []
    homepages: List[str] = []
    shas: List[str] = []
    block_depth = 0

    for lineno, raw_line in enumerate(lines, start=1):
        code = _strip_comment(raw_line)
        stripped = code.strip()
        if not stripped:
            continue
        if _CLASS_RE.match(code):
            has_class = True
        url_match = _URL_LINE_RE.match(code)
        if url_match:
            urls.append(url_match.group(1))
        hp_match = _HOMEPAGE_LINE_RE.match(code)
        if hp_match:
            homepages.append(hp_match.group(1))
        sha_match = _SHA_LINE_RE.match(code)
        if sha_match:
            shas.append(sha_match.group(1))
        if "virtualenv_install_with_resources" in code:
            has_virtualenv = True
        if _TEST_DO_RE.match(code):
            has_test_do = True

        # Balance Ruby block openers vs `end`.
        opens = 0
        if _OPENER_RE.match(code):
            opens += 1
        elif _INLINE_DO_RE.search(code):
            opens += 1
        block_depth += opens
        if _END_RE.match(code):
            block_depth -= 1
            if block_depth < 0:
                errors.append(f"unmatched 'end' at line {lineno}")
                block_depth = 0

    if not has_class:
        errors.append(f"missing 'class {FORMULA_CLASS} < Formula'")
    if len(urls) != 1:
        errors.append(f"expected exactly 1 url declaration, found {len(urls)}")
    else:
        try:
            validate_url(urls[0])
        except ValueError as exc:
            errors.append(str(exc))
    for hp in homepages:
        try:
            validate_url(hp)
        except ValueError as exc:
            errors.append(f"invalid homepage: {exc}")
    if len(shas) != 1:
        errors.append(f"expected exactly 1 sha256 declaration, found {len(shas)}")
    else:
        try:
            validate_sha256(shas[0])
        except ValueError as exc:
            errors.append(str(exc))
    if not has_virtualenv:
        errors.append("missing 'virtualenv_install_with_resources'")
    if not has_test_do:
        errors.append("missing 'test do' block")
    if block_depth != 0:
        errors.append(f"unbalanced Ruby blocks (depth={block_depth})")

    return errors


def _atomic_write_text(path_str: str, content: str) -> None:
    target = os.path.abspath(os.path.expanduser(path_str))
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=parent or ".",
            prefix=".ai-cli-tokens-rb-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(content)
            handle.flush()
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


class _SingleLineParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise ValueError(message)


def _build_parser() -> _SingleLineParser:
    parser = _SingleLineParser(
        prog="build_homebrew_formula.py",
        description="Generate or validate a Homebrew Python formula for ai-cli-tokens (zero network).",
    )
    parser.add_argument("--version", metavar="X.Y.Z", help="Release version in X.Y.Z semver format")
    parser.add_argument("--url", metavar="HTTPS_URL", help="Release sdist HTTPS URL (no query/fragment)")
    parser.add_argument("--sha256", metavar="HEX", help="Expected 64-hex SHA256 digest")
    parser.add_argument("--sdist", metavar="PATH", help="Local .tar.gz sdist archive to hash offline")
    parser.add_argument("--output", metavar="PATH", help="Output formula path (atomic write), or '-' for stdout")
    parser.add_argument("--check", metavar="PATH", help="Validate an existing formula.rb file offline")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    _ensure_utf8_stdio()
    parser = _build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except ValueError as exc:
        return _error(str(exc))

    if args.check:
        if args.version or args.url or args.sha256 or args.sdist or args.output:
            return _error("--check cannot be combined with generation flags")
        if _has_control_or_newline(args.check):
            return _error(f"invalid --check path: {args.check!r}")
        check_path = Path(args.check)
        if not check_path.is_file():
            return _error(f"formula file not found: {args.check!r}")
        try:
            text = check_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return _error(f"could not read {args.check!r}: {exc}")
        problems = check_formula(text)
        if problems:
            return _error("; ".join(problems))
        print(f"OK: {args.check}")
        return 0

    if not args.version:
        return _error("missing required argument: --version")
    if not args.url:
        return _error("missing required argument: --url")
    if bool(args.sha256) == bool(args.sdist):
        return _error("specify exactly one of --sha256 or --sdist")

    try:
        version = validate_version(args.version)
        url = validate_url(args.url)
        digest = validate_sha256(args.sha256) if args.sha256 else sha256_file(args.sdist)
        if args.output is not None:
            validate_output_path(args.output)
        formula = render_formula(version=version, url=url, sha256=digest)
    except (ValueError, OSError) as exc:
        return _error(str(exc))

    problems = check_formula(formula)
    if problems:
        return _error("; ".join(problems))

    if args.output and args.output != "-":
        try:
            _atomic_write_text(args.output, formula)
        except OSError as exc:
            return _error(f"could not write {args.output!r}: {exc}")
        return 0

    sys.stdout.write(formula)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
