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
  python3 scripts/build_homebrew_formula.py --verify-formula Formula/ai-cli-tokens.rb
  python3 scripts/build_homebrew_formula.py --tap-readme README.md

Guarantees:
- Python stdlib only, zero network requests.
- Strictly validates semver version, HTTPS URL (no query/fragment/newlines),
  and 64-hex SHA256 (or computes SHA256 offline from a local `.tar.gz` sdist).
- Atomic file writes via temp file + `os.replace`.
- Offline `--check` validates class name, HTTPS URL, 64-hex SHA256,
  `virtualenv_install_with_resources`, `test do`, zero `/Users/` paths, and
  balanced Ruby block openers (`class`/`def`/`do`/etc.) vs `end`.
- Offline `--verify-formula` strictly validates class, `desc`, canonical
  `homepage`, HTTPS PyPI/GitHub sdist `url`, 64-char lowercase hex `sha256`,
  `license "MIT"`, Python dependency, non-empty `test do` block, balanced Ruby
  blocks, zero local paths (`/Users/`, `/home/`, `C:\\Users\\`), and zero
  hardcoded secrets.
- Offline `--tap-readme` generates a clean `LingXi-fur/homebrew-tap` README.md
  with atomic write.
- Errors on stderr with exit code 2.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlsplit

FORMULA_CLASS = "AiCliTokens"
DEFAULT_DESC = "Private, local-first token analytics for AI coding CLIs"
DEFAULT_HOMEPAGE = "https://github.com/LingXi-fur/tokens"
DEFAULT_LICENSE = "MIT"
DEFAULT_PYTHON = "python@3.13"
TAP_NAME = "LingXi-fur/tap"
FORMULA_NAME = "ai-cli-tokens"

def _compile_directive_re(name: str) -> re.Pattern[str]:
    return re.compile(
        rf'^\s*{name}(?:\s+(?:"([^"]*)"|\'([^\']*)\')|\(\s*(?:"([^"]*)"|\'([^\']*)\')\s*\))\s*$'
    )


def _match_directive(pattern: re.Pattern[str], code: str) -> Optional[str]:
    match = pattern.match(code)
    if not match:
        return None
    for group in match.groups():
        if group is not None:
            return group
    return None


_SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CLASS_RE = re.compile(r"^\s*class\s+AiCliTokens\s*<\s*Formula\s*$")
_DESC_LINE_RE = _compile_directive_re("desc")
_URL_LINE_RE = _compile_directive_re("url")
_HOMEPAGE_LINE_RE = _compile_directive_re("homepage")
_SHA_LINE_RE = _compile_directive_re("sha256")
_LICENSE_LINE_RE = _compile_directive_re("license")
_DEPENDS_ON_LINE_RE = _compile_directive_re("depends_on")
_PYTHON_DEP_VALUE_RE = re.compile(r"^python@3(?:\.\d+)?$")
_TEST_DO_RE = re.compile(r"^\s*test\s+do\b")
_OPENER_RE = re.compile(r"^\s*(?:class|module|def|if|unless|case|while|until|for|begin)\b")
_INLINE_DO_RE = re.compile(r"\bdo(?:\s*\|[^|]*\|)?\s*$")
_END_RE = re.compile(r"^\s*end\b")
_LOCAL_USER_PATH_RE = re.compile(r"/Users/|(?i:[A-Za-z]:\\Users\\)")
_VERIFY_LOCAL_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/(?:Users|home)/|(?i:[A-Za-z]:\\Users\\)")
_PYPROJECT_VERSION_RE = re.compile(r'^version\s*=\s*"([^"]+)"\s*$')
_ALLOWED_SDIST_HOSTS = frozenset({"github.com", "files.pythonhosted.org", "pypi.org"})
_GITHUB_REPO_PREFIX = "/lingxi-fur/tokens/"
_SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("api-key-sk", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("pypi-token", re.compile(r"\bpypi-[A-Za-z0-9_-]{20,}")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("private-key-pem", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer-token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{16,}")),
    (
        "hardcoded-credential",
        re.compile(
            r"(?i)\b(?:api_?key|access_?token|auth_?token|client_?secret|password"
            r"|aws_?secret_?access_?key|secret_?access_?key|secret_?key)"
            r"\s*(?:=>|[:=])\s*[\"'][^\"']{8,}[\"']"
        ),
    ),
)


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


def _contains_secret(text: str) -> bool:
    return any(pattern.search(text) for _, pattern in _SECRET_PATTERNS)


def _safe_error_value(value: str, *, is_url: bool = False) -> str:
    if _contains_secret(value) or _has_control_or_newline(value):
        return "<redacted>"
    if is_url:
        parsed = urlsplit(value)
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            return "<redacted>"
    return repr(value)


def validate_url(url: str) -> str:
    if not isinstance(url, str) or not url or _has_control_or_newline(url):
        raise ValueError("invalid --url: must be a single-line HTTPS URL")
    safe_url = _safe_error_value(url, is_url=True)
    if any(ch.isspace() for ch in url) or '"' in url or "\\" in url:
        raise ValueError(f"invalid --url: {safe_url}; unexpected whitespace or quote characters")
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        raise ValueError(f"invalid --url: {safe_url}; scheme must be https")
    if not parsed.netloc or parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"invalid --url: {safe_url}; must have a valid host without credentials")
    if parsed.query or parsed.fragment or "?" in url or "#" in url:
        raise ValueError(f"invalid --url: {safe_url}; query strings and fragments are not allowed")
    return url


def validate_sha256(digest: str) -> str:
    if not isinstance(digest, str) or _has_control_or_newline(digest):
        raise ValueError("invalid --sha256: expected 64 hexadecimal characters")
    normalized = digest.strip().lower()
    if not _SHA256_RE.fullmatch(normalized):
        raise ValueError(f"invalid --sha256: {_safe_error_value(digest)}; expected 64 hexadecimal characters")
    return normalized


def validate_output_path(path_str: str, *, flag: str = "--output") -> str:
    if path_str == "-":
        return "-"
    if not isinstance(path_str, str) or not path_str.strip() or _has_control_or_newline(path_str):
        raise ValueError(f"invalid {flag}: {path_str!r}")
    if path_str.endswith(("/", "\\")):
        raise ValueError(f"invalid {flag}: {path_str!r}; must be a file path")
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
        f'    require "json"\n'
        f'    assert_match version.to_s, shell_output("#{{bin}}/tokens --version")\n'
        f'    assert_match "usage:", shell_output("#{{bin}}/tokens --help")\n'
        f'    isolated_home = testpath/"home"\n'
        f"    isolated_home.mkpath\n"
        f'    ENV["HOME"] = isolated_home.to_s\n'
        f'    ENV["USERPROFILE"] = isolated_home.to_s\n'
        f'    ENV["XDG_CONFIG_HOME"] = (isolated_home/".config").to_s\n'
        f'    status = JSON.parse(shell_output("#{{bin}}/tokens setup status --json"))\n'
        f'    assert_equal "setup status", status["command"]\n'
        f'    assert_kind_of Integer, status.dig("summary", "total")\n'
        f"  end\n"
        f"end\n"
    )


def _strip_comment(line: str) -> str:
    """Strip a Ruby line comment outside single- or double-quoted strings."""
    quote: Optional[str] = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and quote is not None:
            escaped = True
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
            continue
        if ch == "#":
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
        url_val = _match_directive(_URL_LINE_RE, code)
        if url_val is not None:
            urls.append(url_val)
        hp_val = _match_directive(_HOMEPAGE_LINE_RE, code)
        if hp_val is not None:
            homepages.append(hp_val)
        sha_val = _match_directive(_SHA_LINE_RE, code)
        if sha_val is not None:
            shas.append(sha_val)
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


def _decode_path_safely(raw_path: str) -> str:
    """Iteratively percent-decode a URL path to detect encoded traversal bypasses."""
    if re.search(r"%(?:2f|5c)", raw_path, flags=re.IGNORECASE):
        raise ValueError("invalid url: encoded path separator (%2f or %5c) is not allowed")
    decoded = raw_path
    for _ in range(5):
        next_decoded = unquote(decoded)
        if next_decoded == decoded:
            return decoded
        decoded = next_decoded
    raise ValueError("invalid url: excessive percent-encoding in path")


def _validate_sdist_url_strict(url: str) -> str:
    """Validate that a formula URL is a trusted HTTPS PyPI or GitHub sdist."""
    validate_url(url)
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.port is not None or parsed.netloc.lower() != host:
        raise ValueError("invalid url: unexpected port or authority component")
    if host not in _ALLOWED_SDIST_HOSTS:
        raise ValueError(
            f"invalid url host {host!r}; expected one of: {', '.join(sorted(_ALLOWED_SDIST_HOSTS))}"
        )
    decoded_path = _decode_path_safely(parsed.path)
    if _has_control_or_newline(decoded_path):
        raise ValueError("invalid url: path contains control characters")
    if "\\" in decoded_path or ".." in decoded_path.split("/"):
        raise ValueError("invalid url: path traversal segments are not allowed")
    path_lower = decoded_path.lower()
    if host == "github.com" and not path_lower.startswith(_GITHUB_REPO_PREFIX):
        raise ValueError(
            f"invalid GitHub url: expected path under {_GITHUB_REPO_PREFIX}"
        )
    if not path_lower.endswith((".tar.gz", ".tgz")):
        raise ValueError("invalid url: expected a .tar.gz or .tgz sdist archive")
    return host


def _scan_local_paths_and_secrets(text: str) -> List[str]:
    """Scan raw formula text (including comments) for local paths and secrets."""
    errors: List[str] = []
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        if _VERIFY_LOCAL_PATH_RE.search(raw_line):
            errors.append(
                f"line {lineno}: formula must not contain local user paths (/Users/, /home/, or C:\\Users\\)"
            )
        for rule_name, pattern in _SECRET_PATTERNS:
            if pattern.search(raw_line):
                errors.append(f"line {lineno}: potential hardcoded secret detected ({rule_name})")
    return errors


def verify_formula(text: str) -> Tuple[List[str], Dict[str, str]]:
    """Strictly verify a generated Homebrew formula offline.

    Returns ``(errors, summary)``. ``errors`` is empty when valid.
    """
    errors: List[str] = _scan_local_paths_and_secrets(text)

    class_count = 0
    descs: List[str] = []
    homepages: List[str] = []
    urls: List[str] = []
    shas: List[str] = []
    licenses: List[str] = []
    python_deps: List[str] = []
    has_virtualenv_include = False
    has_virtualenv_install = False
    test_do_count = 0
    test_do_has_body = False
    test_do_depth: Optional[int] = None
    block_depth = 0

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        code = _strip_comment(raw_line)
        stripped = code.strip()
        if not stripped:
            continue

        is_test_do_opener = bool(_TEST_DO_RE.match(code))
        is_end = bool(_END_RE.match(code))

        if test_do_depth is not None and not is_end:
            test_do_has_body = True

        if _CLASS_RE.match(code):
            class_count += 1
        desc_val = _match_directive(_DESC_LINE_RE, code)
        if desc_val is not None:
            descs.append(desc_val)
        hp_val = _match_directive(_HOMEPAGE_LINE_RE, code)
        if hp_val is not None:
            homepages.append(hp_val)
        url_val = _match_directive(_URL_LINE_RE, code)
        if url_val is not None:
            urls.append(url_val)
        sha_val = _match_directive(_SHA_LINE_RE, code)
        if sha_val is not None:
            shas.append(sha_val)
        lic_val = _match_directive(_LICENSE_LINE_RE, code)
        if lic_val is not None:
            licenses.append(lic_val)
        dep_val = _match_directive(_DEPENDS_ON_LINE_RE, code)
        if dep_val is not None and _PYTHON_DEP_VALUE_RE.fullmatch(dep_val):
            python_deps.append(dep_val)
        if "Language::Python::Virtualenv" in code:
            has_virtualenv_include = True
        if "virtualenv_install_with_resources" in code:
            has_virtualenv_install = True
        if is_test_do_opener:
            test_do_count += 1

        opens = 0
        if _OPENER_RE.match(code) or is_test_do_opener or _INLINE_DO_RE.search(code):
            opens = 1
        block_depth += opens
        if is_test_do_opener and test_do_depth is None:
            test_do_depth = block_depth
        if is_end:
            if test_do_depth is not None and block_depth == test_do_depth:
                test_do_depth = None
            block_depth -= 1
            if block_depth < 0:
                errors.append(f"line {lineno}: unmatched 'end'")
                block_depth = 0

    if class_count != 1:
        errors.append(f"expected exactly 1 'class {FORMULA_CLASS} < Formula' declaration, found {class_count}")

    if len(descs) != 1:
        errors.append(f"expected exactly 1 desc declaration, found {len(descs)}")
    elif not descs[0].strip() or _has_control_or_newline(descs[0]):
        errors.append("desc must be a non-empty single-line string")

    if len(homepages) != 1:
        errors.append(f"expected exactly 1 homepage declaration, found {len(homepages)}")
    elif homepages[0] != DEFAULT_HOMEPAGE:
        errors.append(f'homepage must be "{DEFAULT_HOMEPAGE}"')

    url_host = ""
    if len(urls) != 1:
        errors.append(f"expected exactly 1 url declaration, found {len(urls)}")
    else:
        try:
            url_host = _validate_sdist_url_strict(urls[0])
        except ValueError as exc:
            errors.append(str(exc))

    sha_value = ""
    if len(shas) != 1:
        errors.append(f"expected exactly 1 sha256 declaration, found {len(shas)}")
    else:
        candidate = shas[0]
        if not candidate:
            errors.append("sha256 must not be empty")
        elif not _SHA256_RE.fullmatch(candidate):
            errors.append("invalid sha256: must be 64 lowercase hexadecimal characters")
        elif candidate == "0" * 64:
            errors.append("invalid sha256: all-zero placeholder digest is not allowed")
        else:
            sha_value = candidate

    if len(licenses) != 1:
        errors.append(f"expected exactly 1 license declaration, found {len(licenses)}")
    elif licenses[0] != DEFAULT_LICENSE:
        errors.append(f'license must be "{DEFAULT_LICENSE}"')

    if not python_deps:
        errors.append('missing Python dependency declaration (e.g. depends_on "python@3.13")')
    if not has_virtualenv_include:
        errors.append("missing 'include Language::Python::Virtualenv'")
    if not has_virtualenv_install:
        errors.append("missing 'virtualenv_install_with_resources'")

    if test_do_count == 0:
        errors.append("missing 'test do ... end' block")
    elif test_do_count > 1:
        errors.append(f"expected exactly 1 'test do' block, found {test_do_count}")
    elif not test_do_has_body:
        errors.append("'test do ... end' block must not be empty")

    if block_depth != 0:
        errors.append(f"unbalanced Ruby blocks (depth={block_depth})")

    summary: Dict[str, str] = {
        "class": FORMULA_CLASS,
        "license": licenses[0] if licenses else "",
        "python": python_deps[0] if python_deps else "",
        "sha256": sha_value[:12] if sha_value else "",
        "url_host": url_host,
    }
    return errors, summary


def read_project_version(pyproject_path: Optional[Path] = None) -> str:
    """Read and validate the current release version from pyproject.toml."""
    path = pyproject_path or (Path(__file__).resolve().parents[1] / "pyproject.toml")
    text = path.read_text(encoding="utf-8")
    in_project = False
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
            continue
        if in_project:
            match = _PYPROJECT_VERSION_RE.match(stripped)
            if match:
                return validate_version(match.group(1))
    raise ValueError(f"could not determine project version from {path.name}")


def render_tap_readme(
    *,
    version: str,
    homepage: str = DEFAULT_HOMEPAGE,
    license_id: str = DEFAULT_LICENSE,
) -> str:
    """Render a clean README.md ready for the `LingXi-fur/homebrew-tap` repository."""
    validate_version(version)
    validate_url(homepage)
    if not license_id or _has_control_or_newline(license_id) or '"' in license_id:
        raise ValueError(f"invalid license: {license_id!r}")

    return (
        "# homebrew-tap\n"
        "\n"
        f"Official Homebrew tap for [`{FORMULA_NAME}`]({homepage}) — {DEFAULT_DESC.lower()}.\n"
        "\n"
        f"Current formula version: `{version}`\n"
        "\n"
        "## Install\n"
        "\n"
        "```sh\n"
        f"brew tap {TAP_NAME}\n"
        f"brew install {FORMULA_NAME}\n"
        "```\n"
        "\n"
        "Or in a single command:\n"
        "\n"
        "```sh\n"
        f"brew install {TAP_NAME}/{FORMULA_NAME}\n"
        "```\n"
        "\n"
        "## Upgrade\n"
        "\n"
        "```sh\n"
        "brew update\n"
        f"brew upgrade {FORMULA_NAME}\n"
        "```\n"
        "\n"
        "## Verify Installation\n"
        "\n"
        "```sh\n"
        f"brew test {FORMULA_NAME}\n"
        "tokens --version\n"
        "```\n"
        "\n"
        "## Links\n"
        "\n"
        f"- Main repository: {homepage}\n"
        f"- Formula: `Formula/{FORMULA_NAME}.rb`\n"
        f"- License: {license_id}\n"
    )


def _atomic_write_text(
    path_str: str,
    content: str,
    *,
    prefix: str = ".ai-cli-tokens-rb-",
) -> None:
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
            prefix=prefix,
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
    parser.add_argument(
        "--verify-formula",
        metavar="PATH",
        help="Strictly verify an existing formula.rb file offline (prints per-error diagnostics on failure)",
    )
    parser.add_argument(
        "--tap-readme",
        metavar="PATH",
        help="Generate a LingXi-fur/homebrew-tap README.md (atomic write), or '-' for stdout",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    _ensure_utf8_stdio()
    parser = _build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except ValueError as exc:
        return _error(str(exc))

    if args.check is not None and args.verify_formula is not None:
        return _error("--check and --verify-formula cannot be used together")

    if args.check is not None:
        if args.version or args.url or args.sha256 or args.sdist or args.output or args.tap_readme:
            return _error("--check cannot be combined with generation flags")
        if not args.check or _has_control_or_newline(args.check):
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

    if args.verify_formula is not None:
        if args.version or args.url or args.sha256 or args.sdist or args.output or args.tap_readme:
            return _error("--verify-formula cannot be combined with generation flags")
        if not args.verify_formula or _has_control_or_newline(args.verify_formula):
            return _error(f"invalid --verify-formula path: {args.verify_formula!r}")
        verify_path = Path(args.verify_formula)
        if not verify_path.is_file():
            return _error(f"formula file not found: {args.verify_formula!r}")
        try:
            text = verify_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return _error(f"could not read {args.verify_formula!r}: {exc}")
        problems, summary = verify_formula(text)
        if problems:
            for item in problems:
                _error(item)
            return 2
        print(
            f"OK: {args.verify_formula} "
            f"(class={summary['class']}, license={summary['license']}, "
            f"python={summary['python']}, sha256={summary['sha256']}..., "
            f"url_host={summary['url_host']})"
        )
        return 0

    wants_formula = bool(args.url or args.sha256 or args.sdist or args.output)
    if args.tap_readme and not wants_formula:
        try:
            validate_output_path(args.tap_readme, flag="--tap-readme")
            version = validate_version(args.version) if args.version else read_project_version()
            readme = render_tap_readme(version=version)
        except (ValueError, OSError) as exc:
            return _error(str(exc))
        if _VERIFY_LOCAL_PATH_RE.search(readme):
            return _error("generated tap README must not contain local user paths")
        if args.tap_readme == "-":
            sys.stdout.write(readme)
            sys.stdout.flush()
            return 0
        try:
            _atomic_write_text(args.tap_readme, readme, prefix=".homebrew-tap-readme-")
        except OSError as exc:
            return _error(f"could not write {args.tap_readme!r}: {exc}")
        return 0

    if not args.version:
        return _error("missing required argument: --version")
    if not args.url:
        return _error("missing required argument: --url")
    if bool(args.sha256) == bool(args.sdist):
        return _error("specify exactly one of --sha256 or --sdist")

    if args.tap_readme == "-" and (not args.output or args.output == "-"):
        return _error("cannot stream both formula and --tap-readme to stdout")

    try:
        version = validate_version(args.version)
        url = validate_url(args.url)
        digest = validate_sha256(args.sha256) if args.sha256 else sha256_file(args.sdist)
        if args.output is not None:
            validate_output_path(args.output)
        if args.tap_readme is not None:
            validate_output_path(args.tap_readme, flag="--tap-readme")
        formula = render_formula(version=version, url=url, sha256=digest)
        readme = render_tap_readme(version=version) if args.tap_readme else None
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
    else:
        sys.stdout.write(formula)
        sys.stdout.flush()

    if readme is not None:
        if _VERIFY_LOCAL_PATH_RE.search(readme):
            return _error("generated tap README must not contain local user paths")
        if args.tap_readme == "-":
            sys.stdout.write(readme)
            sys.stdout.flush()
        else:
            try:
                _atomic_write_text(args.tap_readme, readme, prefix=".homebrew-tap-readme-")
            except OSError as exc:
                return _error(f"could not write {args.tap_readme!r}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
