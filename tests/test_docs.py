from tests import _hermetic  # noqa: F401
import re
import unittest
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
PUBLIC_DEMO = DOCS / "demo" / "index.html"
DASHBOARD_ASSETS = ROOT / "src" / "tokens_cli" / "dashboard_assets"
ENGLISH_PAGES = {
    "index.html",
    "getting-started.html",
    "cli.html",
    "dashboard.html",
    "data-and-privacy.html",
    "architecture.html",
    "faq.html",
    "billing-basics.html",
}
REQUIRED_PAGES = ENGLISH_PAGES | {"404.html"}
CHINESE_PAGES = {f"zh/{name}" for name in ENGLISH_PAGES}
REQUIRED_ASSETS = {
    "assets/site.css",
    "assets/site.js",
    "assets/readme-preview.png",
    "assets/readme-preview.svg",
    "favicon.svg",
    "robots.txt",
    "sitemap.xml",
}
UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-"
    r"[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\b"
)
SESSION_RE = re.compile(
    r"\b(?:session|conversation|thread)[_-]?(?:id[_-]?)?"
    r"[0-9a-fA-F]{16,}\b",
    re.IGNORECASE,
)


class DocumentParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lang = None
        self.title_parts = []
        self.in_title = False
        self.has_viewport = False
        self.links = []
        self.resources = []
        self.ids = []
        self.controls = []
        self.missing_labels = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.append(attrs["id"])
        if attrs.get("aria-controls"):
            self.controls.append((tag, attrs["aria-controls"]))
        if tag in {"button", "input", "nav"} and not attrs.get("aria-label"):
            self.missing_labels.append((tag, attrs.get("class", "")))
        if tag == "html":
            self.lang = attrs.get("lang")
        elif tag == "title":
            self.in_title = True
        elif tag == "meta" and attrs.get("name", "").lower() == "viewport":
            self.has_viewport = bool(attrs.get("content"))
        elif tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])
        elif tag == "link" and attrs.get("href"):
            rel = set(attrs.get("rel", "").lower().split())
            if rel & {"stylesheet", "icon", "preload", "modulepreload"}:
                self.resources.append(attrs["href"])
        elif tag == "img" and attrs.get("src"):
            self.resources.append(attrs["src"])
        elif tag == "script" and attrs.get("src"):
            self.resources.append(attrs["src"])

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)

    @property
    def title(self):
        return "".join(self.title_parts).strip()


class DocsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html_files = sorted(DOCS.rglob("*.html"))
        cls.parsers = {}
        for path in cls.html_files:
            parser = DocumentParser()
            parser.feed(path.read_text(encoding="utf-8"))
            cls.parsers[path] = parser

    def test_required_pages_exist(self):
        missing = sorted(
            name for name in REQUIRED_PAGES | CHINESE_PAGES if not (DOCS / name).is_file()
        )
        self.assertEqual([], missing, f"缺少页面: {missing}")

    def test_required_assets_exist(self):
        missing = sorted(name for name in REQUIRED_ASSETS if not (DOCS / name).is_file())
        self.assertEqual([], missing, f"缺少静态资源: {missing}")

    def test_pages_have_metadata(self):
        self.assertTrue(self.html_files, "docs 中没有 HTML 页面")
        for path, parser in self.parsers.items():
            with self.subTest(page=path.name):
                self.assertTrue(parser.title, "缺少非空 title")
                if path.parent == DOCS / "design":
                    # Internal design artifacts (spec prototypes) are single-language
                    # and not part of the bilingual site; any declared en/zh lang is fine.
                    expected = ("en", "zh")
                else:
                    expected = ("zh",) if path.parent == DOCS / "zh" else ("en",)
                self.assertTrue(
                    parser.lang and parser.lang.lower().startswith(expected),
                    f"lang should start with {' or '.join(expected)}",
                )
                self.assertTrue(parser.has_viewport, "缺少 viewport meta")

    def test_every_cli_command_is_documented(self):
        from tokens_cli import cli, service

        commands = list(cli.RANGES)
        parser = service.build_parser()
        action = next(item for item in parser._actions if item.dest == "action")
        commands.extend(f"service {name}" for name in action.choices)
        for path in (DOCS / "cli.html", DOCS / "zh" / "cli.html"):
            text = path.read_text(encoding="utf-8")
            missing = []
            for command in commands:
                if command.startswith("service "):
                    if command not in text and command.replace("service ", "tokens service ", 1) not in text:
                        missing.append(command)
                elif f"<code>{command}</code>" not in text:
                    missing.append(command)
            self.assertEqual([], missing, f"{path.name} 缺少命令说明: {missing}")

    def test_language_switches_are_reciprocal(self):
        for name in sorted(ENGLISH_PAGES):
            english = self.parsers[DOCS / name]
            chinese = self.parsers[DOCS / "zh" / name]
            with self.subTest(page=name):
                self.assertIn(f"zh/{name}", english.links)
                english_href = f"../{name}"
                self.assertGreaterEqual(
                    chinese.links.count(english_href),
                    2,
                    "中文页面的桌面与移动导航都应提供英文入口",
                )

    def test_internal_relative_links_resolve(self):
        missing = []
        for path, parser in self.parsers.items():
            for raw_href in parser.links:
                parts = urlsplit(raw_href)
                if parts.scheme or parts.netloc or raw_href.startswith(("mailto:", "tel:", "javascript:")):
                    continue
                target_path = unquote(parts.path)
                if not target_path:
                    continue
                target = (path.parent / target_path).resolve()
                try:
                    target.relative_to(DOCS.resolve())
                except ValueError:
                    missing.append(f"{path.name}: 链接越出 docs: {raw_href}")
                    continue
                if target_path.endswith("/"):
                    target = target / "index.html"
                if not target.exists():
                    missing.append(f"{path.name}: {raw_href}")
        self.assertEqual([], missing, "无效内部链接:\n" + "\n".join(missing))

    def test_in_page_anchors_resolve(self):
        missing = []
        for path, parser in self.parsers.items():
            ids = set(parser.ids)
            for raw_href in parser.links:
                parts = urlsplit(raw_href)
                if parts.path or not parts.fragment:
                    continue
                if unquote(parts.fragment) not in ids:
                    missing.append(f"{path.name}: {raw_href}")
        self.assertEqual([], missing, "无效页内锚点:\n" + "\n".join(missing))

    def test_referenced_static_resources_exist(self):
        missing = []
        for path, parser in self.parsers.items():
            for raw_ref in parser.resources:
                parts = urlsplit(raw_ref)
                if parts.scheme or parts.netloc or not parts.path:
                    continue
                target = (path.parent / unquote(parts.path)).resolve()
                try:
                    target.relative_to(DOCS.resolve())
                except ValueError:
                    missing.append(f"{path.name}: 资源越出 docs: {raw_ref}")
                    continue
                if not target.is_file():
                    missing.append(f"{path.name}: {raw_ref}")
        self.assertEqual([], missing, "缺失静态资源:\n" + "\n".join(missing))

    def test_docs_do_not_contain_local_identifiers(self):
        violations = []
        for path in sorted(p for p in DOCS.rglob("*") if p.is_file()):
            text = path.read_text(encoding="utf-8", errors="ignore")
            checks = {
                "macOS 用户绝对路径": "/Users/",
                "本机用户名": "a" + "123",
            }
            for label, needle in checks.items():
                if needle in text:
                    violations.append(f"{path.relative_to(DOCS)}: {label}")
            if UUID_RE.search(text):
                violations.append(f"{path.relative_to(DOCS)}: UUID")
            if SESSION_RE.search(text):
                violations.append(f"{path.relative_to(DOCS)}: session 标识")
        self.assertEqual([], violations, "检测到可能的本机/会话泄漏:\n" + "\n".join(violations))

    def test_interactive_controls_are_accessible(self):
        # The public demo is a full application dashboard, not a docs page;
        # its control labeling is covered by the dashboard asset test suite.
        allowed_skips = {PUBLIC_DEMO}
        skipped = []
        violations = []
        for path, parser in self.parsers.items():
            if path == PUBLIC_DEMO:
                skipped.append(path)
                continue
            for tag, css_class in parser.missing_labels:
                violations.append(f"{path.name}: {tag}.{css_class} 缺少 aria-label")
            for tag, control_id in parser.controls:
                if control_id not in parser.ids:
                    violations.append(
                        f"{path.name}: {tag} 的 aria-controls={control_id} 没有对应 id"
                    )
            duplicates = sorted(item for item in set(parser.ids) if parser.ids.count(item) > 1)
            if duplicates:
                violations.append(f"{path.name}: 重复 id {duplicates}")
        self.assertEqual([], violations, "无障碍属性问题:\n" + "\n".join(violations))
        self.assertLessEqual(
            set(skipped),
            allowed_skips,
            "无障碍豁免只允许覆盖公开 Demo 页",
        )

    def test_mobile_escape_resets_expanded_state(self):
        script = (DOCS / "assets/site.js").read_text(encoding="utf-8")
        self.assertIn("event.key === 'Escape'", script)
        self.assertIn("mobilePanel.classList.remove('open')", script)
        self.assertIn("mobileButton.setAttribute('aria-expanded', 'false')", script)

    def test_404_is_self_contained_and_base_aware(self):
        page = (DOCS / "404.html").read_text(encoding="utf-8")
        parser = self.parsers[DOCS / "404.html"]
        external_resources = [ref for ref in parser.resources if not ref.startswith("data:")]
        self.assertFalse(external_resources, "404 不应引用 CSS/JS 等外部资源")
        self.assertIn("location.protocol==='file:'", page)
        self.assertIn("location.hostname.endsWith('github.io')", page)
        self.assertIn("repoBase='/'+segments[0]+'/'", page)
        self.assertIn("document.getElementById('home-button').href=base", page)

    def test_pages_workflow_builds_demo_tests_then_uploads(self):
        workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
        build = "python3 scripts/build_docs_demo.py"
        tests = "python3 -m unittest discover -s tests"
        upload = "actions/upload-pages-artifact"
        for watched in (
            '"scripts/build_docs_demo.py"',
            '"src/tokens_cli/demo.py"',
            '"src/tokens_cli/dashboard_payload.py"',
            '"src/tokens_cli/dashboard_wire.py"',
            '"src/tokens_cli/report_dashboard.py"',
            '"tests/test_docs.py"',
            '"tests/test_docs_demo.py"',
        ):
            self.assertIn(watched, workflow)
        self.assertIn("PYTHONPATH: src", workflow[workflow.index(build):workflow.index(build) + 160])
        self.assertLess(workflow.index(build), workflow.index(tests))
        self.assertLess(
            workflow.index(tests),
            workflow.index(upload),
            "测试应在上传 Pages artifact 之前运行",
        )

    def test_public_demo_conversion_links_are_present(self):
        demo_url = "https://lingxi-fur.github.io/tokens/demo/"
        expected = {
            DOCS / "index.html": 2,
            DOCS / "zh" / "index.html": 2,
            DOCS / "dashboard.html": 1,
            DOCS / "zh" / "dashboard.html": 1,
            DOCS / "getting-started.html": 1,
            DOCS / "zh" / "getting-started.html": 1,
            DOCS / "faq.html": 1,
            DOCS / "zh" / "faq.html": 1,
            DOCS / "assets" / "site.js": 2,
        }
        for path, minimum in expected.items():
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertGreaterEqual(
                    path.read_text(encoding="utf-8").count(demo_url),
                    minimum,
                )

    def test_chinese_demo_links_preserve_language(self):
        url = "https://lingxi-fur.github.io/tokens/demo/"
        for path in (DOCS / "zh").glob("*.html"):
            html = path.read_text(encoding="utf-8")
            self.assertEqual(html.count(url), html.count(url + '?lang=zh"'), path)
        script = (DOCS / "assets/site.js").read_text(encoding="utf-8")
        self.assertIn(f"'{url}?lang=zh'", script)
        self.assertIn(f"'{url}'", script)

    def test_public_readmes_are_demo_first(self):
        demo_url = "https://lingxi-fur.github.io/tokens/demo/"
        preview_url = (
            "https://raw.githubusercontent.com/LingXi-fur/tokens/main/"
            "docs/assets/readme-preview.png"
        )
        readmes = (
            (ROOT / "README.md", "without installing",
             "[![Live demo](https://img.shields.io/badge/demo-try%20in%20browser-2f6fd6)]"),
            (ROOT / "README.zh-CN.md", "无需安装",
             "[![在线 Demo](https://img.shields.io/badge/demo-在线体验-2f6fd6)]"),
        )
        for path, no_install, badge in readmes:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertGreaterEqual(text.count(demo_url), 5)
                entry = demo_url + ("?lang=zh" if path.name == "README.zh-CN.md" else "")
                self.assertIn(badge + f"({entry})", text)
                self.assertEqual(text.count(demo_url), text.count(f"({entry})"))
                self.assertIn(preview_url, text)
                self.assertIn(no_install, text)
                self.assertIn(
                    "git clone https://github.com/LingXi-fur/tokens.git",
                    text,
                )
                self.assertLess(text.index(demo_url), text.index("## "))

    def test_sitemap_and_project_metadata_advertise_demo(self):
        demo_url = "https://lingxi-fur.github.io/tokens/demo/"
        sitemap = ET.parse(DOCS / "sitemap.xml")
        namespace = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        locations = [
            element.text
            for element in sitemap.findall("sm:url/sm:loc", namespace)
        ]
        self.assertIn(demo_url, locations)
        self.assertEqual(1, locations.count(demo_url))

        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        project_urls = pyproject.split("[project.urls]", 1)[1].split(
            "[project.scripts]", 1
        )[0]
        self.assertIn(f'Demo = "{demo_url}"', project_urls)

    def test_workflow_tests_can_import_src_package(self):
        workflows = (
            ("ci.yml", "python -m unittest discover -s tests"),
            ("pages.yml", "python3 -m unittest discover -s tests"),
            ("release.yml", "python -m unittest discover -s tests"),
        )
        for filename, command in workflows:
            workflow = (
                ROOT / ".github" / "workflows" / filename
            ).read_text(encoding="utf-8")
            command_index = workflow.index(command)
            environment = workflow[command_index:command_index + 140]
            self.assertIn(
                "PYTHONPATH: src",
                environment,
                f"{filename} tests must import the src-layout package",
            )

    def test_test_running_workflows_pin_node_22(self):
        workflows = (
            ("ci.yml", "python -m unittest discover -s tests"),
            ("pages.yml", "python3 -m unittest discover -s tests"),
            ("release.yml", "python -m unittest discover -s tests"),
        )
        for filename, command in workflows:
            workflow = (
                ROOT / ".github" / "workflows" / filename
            ).read_text(encoding="utf-8")
            with self.subTest(workflow=filename):
                setup_index = workflow.index("actions/setup-node@v4")
                self.assertIn('node-version: "22"', workflow[setup_index:setup_index + 120])
                self.assertLess(
                    setup_index,
                    workflow.index(command),
                    f"{filename} must set up Node before JavaScript contract tests",
                )

    def test_readmes_and_contributing_document_node_requirement(self):
        documents = (
            ROOT / "README.md",
            ROOT / "README.zh-CN.md",
            ROOT / "CONTRIBUTING.md",
        )
        for path in documents:
            text = path.read_text(encoding="utf-8")
            with self.subTest(document=path.name):
                self.assertRegex(text, re.compile(r"Node\.js 22(?:\+| or newer)"))

    def test_release_workflows_reject_versioned_cache_files(self):
        for filename in ("ci.yml", "release.yml"):
            workflow = (
                ROOT / ".github" / "workflows" / filename
            ).read_text(encoding="utf-8")
            self.assertIn(
                'cache_file = re.compile(r"(?:^|/)records-v\\d+\\.json$")',
                workflow,
            )
            self.assertIn("or cache_file.search(name)", workflow)
            self.assertNotIn('"records-v3.json"', workflow)

    def test_release_workflow_does_not_publish_to_package_indexes(self):
        workflow = (
            ROOT / ".github" / "workflows" / "release.yml"
        ).read_text(encoding="utf-8")
        self.assertNotIn("pypa/gh-action-pypi-publish", workflow)
        self.assertNotIn("id-token: write", workflow)
        self.assertNotIn("environment:\n      name: pypi", workflow)
        self.assertIn("publish-github-release:\n    needs: draft-github-release", workflow)

    def test_live_dashboard_is_documented_as_loopback_and_offline_is_snapshot(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        chinese_readme = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        english_start = (DOCS / "getting-started.html").read_text(encoding="utf-8")
        chinese_start = (DOCS / "zh" / "getting-started.html").read_text(encoding="utf-8")
        english_dashboard = (DOCS / "dashboard.html").read_text(encoding="utf-8")
        chinese_dashboard = (DOCS / "zh" / "dashboard.html").read_text(encoding="utf-8")

        for text in (readme, chinese_readme, english_start, chinese_start):
            self.assertIn("./run serve --open", text)
            self.assertIn("tokens serve --open", text)
        for text in (readme, chinese_readme, english_dashboard, chinese_dashboard):
            self.assertIn("127.0.0.1", text)
        self.assertIn("generation-time snapshot", english_dashboard)
        self.assertIn("之后新增的日志不会自动进入", chinese_dashboard)

    def test_readme_preview_is_synthetic_and_referenced(self):
        readmes = [
            (ROOT / "README.md").read_text(encoding="utf-8"),
            (ROOT / "README.zh-CN.md").read_text(encoding="utf-8"),
        ]
        preview_path = DOCS / "assets" / "readme-preview.png"
        self.assertTrue(preview_path.is_file())
        self.assertGreater(preview_path.stat().st_size, 10_000)
        self.assertEqual(b"\x89PNG\r\n\x1a\n", preview_path.read_bytes()[:8])
        preview_url = (
            "https://raw.githubusercontent.com/LingXi-fur/tokens/main/"
            "docs/assets/readme-preview.png"
        )
        for readme in readmes:
            self.assertIn(preview_url, readme)
            self.assertRegex(readme, re.compile(r"synthetic|合成", re.IGNORECASE))
            self.assertRegex(readme, re.compile(r"no real local logs|不含真实本地日志", re.IGNORECASE))
            self.assertNotIn("docs/assets/readme-preview.png)", readme.replace(preview_url, ""))

    def test_public_readmes_have_verified_first_run_path(self):
        readmes = [
            (ROOT / "README.md").read_text(encoding="utf-8"),
            (ROOT / "README.zh-CN.md").read_text(encoding="utf-8"),
        ]
        for readme in readmes:
            for command in (
                "git clone https://github.com/LingXi-fur/tokens.git",
                "./run doctor",
                "./run serve --open",
                "./run dashboard --open",
                "python -m pip install -e .",
                "tokens doctor",
                "tokens serve --open",
            ):
                self.assertIn(command, readme)
            self.assertIn("127.0.0.1", readme)
            self.assertIn("tzdata", readme)
            self.assertIn("pipx install ai-cli-tokens", readme)
            self.assertIn("https://pypi.org/project/ai-cli-tokens/", readme)
            self.assertIn("uvx --from ai-cli-tokens tokens serve --open --port 0", readme)
            self.assertNotIn("pip install ai-cli-tokens", readme)
            self.assertNotIn("/v0.2.0/", readme)
            self.assertNotIn("blob/v0.2.0", readme)

    def test_docs_homepages_show_real_preview_and_star_cta(self):
        pages = (
            ("index.html", "assets/readme-preview.png"),
            ("zh/index.html", "../assets/readme-preview.png"),
        )
        for name, preview in pages:
            page = (DOCS / name).read_text(encoding="utf-8")
            with self.subTest(page=name):
                self.assertIn(f'src="{preview}"', page)
                self.assertRegex(page, re.compile(r"synthetic|合成", re.IGNORECASE))
                self.assertRegex(page, re.compile(r"invented|虚构", re.IGNORECASE))
                self.assertIn("https://github.com/LingXi-fur/tokens", page)
                self.assertRegex(page, re.compile(r"Star on GitHub|点亮 Star"))

    def test_demo_command_is_documented_for_both_entry_points(self):
        paths = (
            ROOT / "README.md",
            ROOT / "README.zh-CN.md",
            DOCS / "getting-started.html",
            DOCS / "zh" / "getting-started.html",
        )
        for path in paths:
            text = path.read_text(encoding="utf-8")
            with self.subTest(page=str(path.relative_to(ROOT))):
                self.assertIn("./run demo --open", text)
                self.assertIn("tokens demo --open", text)

    def test_source_checkout_and_editable_install_are_layered(self):
        pages = (
            DOCS / "getting-started.html",
            DOCS / "zh" / "getting-started.html",
            DOCS / "cli.html",
            DOCS / "zh" / "cli.html",
        )
        for path in pages:
            text = path.read_text(encoding="utf-8")
            with self.subTest(page=str(path.relative_to(DOCS))):
                self.assertIn("./run", text)
                self.assertIn("tokens ", text)

        for path in pages[:2]:
            text = path.read_text(encoding="utf-8")
            with self.subTest(install=str(path.relative_to(DOCS))):
                self.assertIn("python -m pip install -e .", text)

        markers = {
            DOCS / "cli.html": ("source checkout", "editable install"),
            DOCS / "zh" / "cli.html": ("源码检出", "editable 安装"),
        }
        for path, expected in markers.items():
            text = path.read_text(encoding="utf-8")
            with self.subTest(markers=str(path.relative_to(DOCS))):
                for marker in expected:
                    self.assertIn(marker, text)

    def test_chinese_cli_documents_nine_command_modes(self):
        chinese_cli = (DOCS / "zh" / "cli.html").read_text(encoding="utf-8")
        self.assertIn("九种命令模式", chinese_cli)
        for command in (
            "day", "week", "month", "all", "dashboard", "demo", "serve", "doctor", "quota",
        ):
            self.assertIn(f"<code>{command}</code>", chinese_cli)

        combined = "\n".join(
            path.read_text(encoding="utf-8") for path in DOCS.rglob("*.html")
        )
        for stale in ("六种命令模式", "七种命令模式", "八种命令模式"):
            self.assertNotIn(stale, combined)

    def test_first_run_instructions_share_one_release_wheel(self):
        wheels = set()
        for filename in ("README.md", "README.zh-CN.md"):
            with self.subTest(filename=filename):
                readme = (ROOT / filename).read_text(encoding="utf-8")
                wheel = re.search(r"^uvx --from (\S+\.whl) ", readme, re.M)
                self.assertIsNotNone(wheel)
                self.assertIn("pipx install " + wheel.group(1) + "\n", readme)
                self.assertIn("https://github.com/LingXi-fur/tokens/issues/new/choose", readme)
                wheels.add(wheel.group(1))
        self.assertEqual(len(wheels), 1)
        self.assertRegex(wheels.pop(), r"/releases/download/v([0-9.]+)/ai_cli_tokens-\1-py3-none-any\.whl$")

    def test_documentation_uses_current_live_refresh_default(self):
        files = [ROOT / "README.md", ROOT / "README.zh-CN.md"] + sorted(
            path for path in DOCS.rglob("*.html")
        )
        combined = "\n".join(path.read_text(encoding="utf-8") for path in files)
        for stale in (
            "every five seconds",
            "default 5.</td>",
            "每 5 秒",
        ):
            self.assertNotIn(stale, combined)
        self.assertIn("every five minutes", combined)
        self.assertIn("每 5 分钟", combined)
        self.assertIn("default 300", combined)

    def test_runtime_dependency_claims_match_windows_timezone_data(self):
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        public_docs = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                ROOT / "README.md",
                ROOT / "README.zh-CN.md",
                DOCS / "architecture.html",
                DOCS / "zh" / "architecture.html",
            )
        )
        self.assertIn("tzdata>=2025.2", project)
        self.assertIn("platform_system == 'Windows'", project)
        self.assertIn("tzdata", public_docs)
        for overclaim in (
            "ZERO RUNTIME DEPENDENCIES",
            "Python standard-library-only runtime",
            "运行时只依赖 Python 标准库",
            "安装后的运行时只依赖 Python 标准库",
        ):
            self.assertNotIn(overclaim, public_docs)

    def test_public_readme_links_are_absolute_or_anchors(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        targets = re.findall(r"!?\[[^]]*\]\(([^)]+)\)", readme)
        relative = [
            target for target in targets
            if not target.startswith(("https://", "http://", "#", "mailto:"))
        ]
        self.assertEqual([], relative, f"Public README contains relative links: {relative}")
        image_sources = re.findall(r"<img\s+[^>]*src=[\"']([^\"']+)", readme)
        self.assertTrue(image_sources)
        self.assertTrue(all(source.startswith("https://") for source in image_sources))

    def test_anonymized_dashboard_is_documented_without_overclaiming(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        pages = "\n".join(
            (DOCS / language / name).read_text(encoding="utf-8")
            for language in (Path(), Path("zh"))
            for name in ("cli.html", "dashboard.html", "data-and-privacy.html", "architecture.html")
        )
        combined = readme + "\n" + pages
        self.assertIn("--anonymize", combined)
        self.assertIn("dashboard-anonymized.html", combined)
        for retained in ("精确日期", "Token", "模型", "逐轮"):
            self.assertIn(retained, combined)
        self.assertTrue("假名化" in combined or "不是完全匿名" in combined)
        for overclaim in (
            "完全匿名，可直接公开",
            "保证匿名，可直接公开",
            "无条件公开",
        ):
            self.assertNotIn(overclaim, combined)

    def test_data_trail_semantics_and_privacy_are_documented(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        dashboard = "\n".join(
            (DOCS / path).read_text(encoding="utf-8")
            for path in ("dashboard.html", "zh/dashboard.html")
        )
        privacy = "\n".join(
            (DOCS / path).read_text(encoding="utf-8")
            for path in ("data-and-privacy.html", "zh/data-and-privacy.html")
        )
        combined = "\n".join((readme, dashboard, privacy))
        for marker in (
            "Data Trail", "数据寻迹", "项目与会话", "平行",
            "不按寻迹模型", "最近 200 轮", "Cache Read", "Other",
            "页面内存", "不写入 URL", "localStorage",
        ):
            self.assertIn(marker, combined)
        self.assertIn("<h2 id=\"trail\">", dashboard)
        self.assertIn("<h3 id=\"trail-state\">", privacy)
        self.assertIn("<kbd>I</kbd>", dashboard)
        for overclaim in (
            "项目与会话自动配对", "Cache Read 等于货币节省",
            "数据寻迹会写入 URL", "数据寻迹会保存到 localStorage",
        ):
            self.assertNotIn(overclaim, combined)

    def test_signal_dock_exactness_and_compare_privacy_are_documented(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        dashboard = "\n".join(
            (DOCS / path).read_text(encoding="utf-8")
            for path in ("dashboard.html", "zh/dashboard.html")
        )
        privacy = "\n".join(
            (DOCS / path).read_text(encoding="utf-8")
            for path in ("data-and-privacy.html", "zh/data-and-privacy.html")
        )
        combined = "\n".join((readme, dashboard, privacy))
        for marker in (
            "Signal Dock", "Exactness Key", "按住对比", "页面内存",
            "项目 / 会话 ID", "固定幻影对比", "compare=1",
            "项目 → 模型", "模型 → 会话", "不写入 URL",
        ):
            self.assertIn(marker, combined)
        self.assertIn('<h2 id="interaction-state">', privacy)
        self.assertIn('<h3 id="signal-state">', privacy)
        for retired in (
            "快捷键与隐藏操作", "点击总数本身只切换数字表达格式",
            "点击总数切换", "项目与会话自动配对",
            "Signal Dock 会写入 URL", "精确层会保存到 localStorage",
        ):
            self.assertNotIn(retired, combined)

    def test_data_moments_and_hidden_gestures_are_retired_in_docs(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        dashboard = "\n".join(
            (DOCS / path).read_text(encoding="utf-8")
            for path in ("dashboard.html", "zh/dashboard.html")
        )
        combined = readme + "\n" + dashboard
        for marker in (
            "趋势注释轨道", "独立 Data Moments 卡片已移除",
            "不依赖双击、右键", "普通复选",
        ):
            self.assertIn(marker, combined)
        for stale in (
            "Alt 点击全选", "右键反选", "双击 solo",
            "点击锁定 · 会话可逐轮回放",
        ):
            self.assertNotIn(stale, combined)

    def test_cache_read_is_not_documented_as_guaranteed_savings(self):
        files = [
            ROOT / "README.md",
            DOCS / "dashboard.html",
            DOCS / "data-and-privacy.html",
            DOCS / "zh" / "dashboard.html",
            DOCS / "zh" / "data-and-privacy.html",
        ]
        dashboard_asset = (DASHBOARD_ASSETS / "dashboard.js").read_text(encoding="utf-8")
        preview_asset = (DOCS / "assets" / "readme-preview.svg").read_text(encoding="utf-8")
        combined = "\n".join(
            path.read_text(encoding="utf-8") for path in files
        ) + "\n" + dashboard_asset + "\n" + preview_asset
        self.assertIn("Cache Read 是缓存 Token", combined)
        for overclaim in (
            "CACHE SAVED", "缓存帮你省了", "钱包松了口气",
            "Cache Read 等于货币节省", "缓存命中 · 省",
        ):
            self.assertNotIn(overclaim, combined)

    def test_docs_do_not_load_third_party_runtime_assets(self):
        remote = []
        for path, parser in self.parsers.items():
            for ref in parser.resources:
                parts = urlsplit(ref)
                if parts.scheme in {"http", "https"} or parts.netloc:
                    remote.append(f"{path.name}: {ref}")
        self.assertEqual([], remote, "检测到远程运行时资源:\n" + "\n".join(remote))

    def test_site_css_matches_apple_dark_and_soft_light_spec(self):
        css = (DOCS / "assets" / "site.css").read_text(encoding="utf-8")
        css_no_comments = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        lowered_all = css_no_comments.lower()

        def iter_top_level_blocks(source):
            blocks = []
            i = 0
            n = len(source)
            while i < n:
                while i < n and source[i].isspace():
                    i += 1
                if i >= n:
                    break
                brace = source.find("{", i)
                if brace == -1:
                    break
                header = " ".join(source[i:brace].split())
                depth = 1
                j = brace + 1
                while j < n and depth > 0:
                    if source[j] == "{":
                        depth += 1
                    elif source[j] == "}":
                        depth -= 1
                    j += 1
                blocks.append((header, source[brace + 1 : j - 1]))
                i = j
            return blocks

        def parse_declarations(body):
            decls = {}
            for chunk in body.split(";"):
                chunk = chunk.strip()
                if not chunk or ":" not in chunk:
                    continue
                name, value = chunk.split(":", 1)
                decls[name.strip()] = " ".join(value.split())
            return decls

        top_blocks = iter_top_level_blocks(css_no_comments)

        root_blocks = [body for header, body in top_blocks if header == ":root"]
        self.assertEqual(1, len(root_blocks), "site.css 应包含唯一默认暗色 :root 块")
        dark_vars = parse_declarations(root_blocks[0])

        explicit_light_blocks = [
            body for header, body in top_blocks if header == ':root[data-theme="light"]'
        ]
        self.assertEqual(1, len(explicit_light_blocks), "site.css 应包含显式柔和浅色主题块")

        media_light_blocks = [
            body
            for header, body in top_blocks
            if header == "@media (prefers-color-scheme: light)"
        ]
        self.assertEqual(1, len(media_light_blocks), "site.css 应包含系统浅色媒体查询块")
        media_light_inner = iter_top_level_blocks(media_light_blocks[0])
        self.assertEqual(
            [(':root:not([data-theme="dark"])',)],
            [(header,) for header, _ in media_light_inner],
        )

        # 1. 全站不含渐变、外部字体或远程 CDN
        for forbidden in ("linear-gradient", "radial-gradient", "conic-gradient", "@import", "http://", "https://"):
            self.assertNotIn(forbidden, lowered_all, f"site.css 不应包含 {forbidden}")

        # 2. 默认暗色变量对齐 spec.md
        expected_dark = {
            "--bg-page": "#000000",
            "--bg-surface": "#1C1C1E",
            "--bg-surface-alt": "#2C2C2E",
            "--bg-elevated": "#2C2C2E",
            "--fill-control": "#3A3A3C",
            "--text-primary": "#F5F5F7",
            "--text-secondary": "#98989D",
            "--text-tertiary": "#6E6E73",
            "--text-on-accent": "#FFFFFF",
            "--separator": "rgba(84, 84, 88, 0.58)",
            "--separator-strong": "rgba(84, 84, 88, 0.85)",
            "--accent": "#0A84FF",
            "--accent-tint": "rgba(10, 132, 255, 0.14)",
            "--status-success": "#30D158",
            "--status-warning": "#FF9F0A",
            "--status-error": "#FF453A",
            "--glass-bg": "rgba(28, 28, 30, 0.72)",
            "color-scheme": "dark",
        }
        for key, expected_value in expected_dark.items():
            with self.subTest(dark_var=key):
                self.assertEqual(expected_value, dark_vars.get(key))

        # 3. 柔和浅色变量对齐 spec.md，大面积表面不使用纯白 #FFFFFF
        expected_light = {
            "--bg-page": "#E8E8ED",
            "--bg-surface": "#F6F6F8",
            "--bg-surface-alt": "#E2E2E8",
            "--bg-elevated": "#F8F8FA",
            "--fill-control": "#FAFAFC",
            "--text-primary": "#1D1D1F",
            "--text-secondary": "#5A5A5F",
            "--text-tertiary": "#6E6E73",
            "--text-on-accent": "#FFFFFF",
            "--separator": "rgba(60, 60, 67, 0.16)",
            "--separator-strong": "rgba(60, 60, 67, 0.28)",
            "--accent": "#0066CC",
            "--accent-tint": "rgba(0, 102, 204, 0.10)",
            "--status-success": "#1D7E36",
            "--status-warning": "#A84A00",
            "--status-error": "#C91224",
            "--glass-bg": "rgba(246, 246, 248, 0.78)",
            "color-scheme": "light",
        }
        explicit_light_vars = parse_declarations(explicit_light_blocks[0])
        media_light_vars = parse_declarations(media_light_inner[0][1])
        self.assertEqual(explicit_light_vars, media_light_vars)
        for key, expected_value in expected_light.items():
            with self.subTest(light_var=key):
                self.assertEqual(expected_value, explicit_light_vars.get(key))
        for surface_var in ("--bg-page", "--bg-surface", "--bg-surface-alt", "--bg-elevated", "--fill-control"):
            self.assertNotIn(
                explicit_light_vars.get(surface_var, "").lower(),
                {"#fff", "#ffffff", "white"},
                f"柔和浅色 {surface_var} 不应使用纯白",
            )

        # 4. 毛玻璃、无障碍减少动效与无障碍减少透明均生效
        self.assertIn("backdrop-filter: blur(20px) saturate(180%)", css_no_comments)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css_no_comments)
        self.assertIn("@media (prefers-reduced-transparency: reduce)", css_no_comments)

    def test_billing_basics_pages_parity_links_and_sitemap(self):
        en_path = DOCS / "billing-basics.html"
        zh_path = DOCS / "zh" / "billing-basics.html"
        self.assertTrue(en_path.is_file(), "缺少英文 billing-basics.html")
        self.assertTrue(zh_path.is_file(), "缺少中文 zh/billing-basics.html")

        h2_id_re = re.compile(r'<h2\b[^>]*\bid="([^"]+)"')
        en_h2_ids = h2_id_re.findall(en_path.read_text(encoding="utf-8"))
        zh_h2_ids = h2_id_re.findall(zh_path.read_text(encoding="utf-8"))
        self.assertTrue(en_h2_ids, "billing-basics.html 缺少带 id 的 h2 标题")
        self.assertEqual(
            en_h2_ids,
            zh_h2_ids,
            "中英 billing-basics.html 的 <h2 id> 必须一一对应",
        )

        # Verify every internal link and target anchor (in-page and cross-page).
        broken = []
        for page_path in (en_path, zh_path):
            parser = self.parsers[page_path]
            for raw_href in parser.links:
                parts = urlsplit(raw_href)
                if parts.scheme or parts.netloc or raw_href.startswith(("mailto:", "tel:", "javascript:")):
                    continue
                target_path = unquote(parts.path)
                fragment = unquote(parts.fragment)
                if target_path:
                    target = (page_path.parent / target_path).resolve()
                    try:
                        target.relative_to(DOCS.resolve())
                    except ValueError:
                        broken.append(f"{page_path.relative_to(DOCS)}: 链接越出 docs: {raw_href}")
                        continue
                    if target_path.endswith("/"):
                        target = target / "index.html"
                    if not target.is_file():
                        broken.append(f"{page_path.relative_to(DOCS)}: 目标不存在: {raw_href}")
                        continue
                else:
                    target = page_path
                if fragment:
                    target_parser = self.parsers.get(target)
                    if target_parser is None or fragment not in set(target_parser.ids):
                        broken.append(f"{page_path.relative_to(DOCS)}: 锚点不存在: {raw_href}")
        self.assertEqual([], broken, "billing-basics 存在无效链接或锚点:\n" + "\n".join(broken))

        # Entry links from FAQ and homepages.
        for entry_page in (
            DOCS / "faq.html",
            DOCS / "zh" / "faq.html",
            DOCS / "index.html",
            DOCS / "zh" / "index.html",
        ):
            self.assertIn(
                "billing-basics.html",
                self.parsers[entry_page].links,
                f"{entry_page.relative_to(DOCS)} 缺少 billing-basics.html 入口链接",
            )

        # Sitemap includes both English and Chinese billing-basics pages.
        sitemap = ET.parse(DOCS / "sitemap.xml")
        namespace = {
            "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
            "xhtml": "http://www.w3.org/1999/xhtml",
        }
        locations = [
            element.text
            for element in sitemap.findall("sm:url/sm:loc", namespace)
        ]
        alternates = [
            element.attrib.get("href")
            for element in sitemap.findall("sm:url/xhtml:link", namespace)
        ]
        en_url = "https://lingxi-fur.github.io/tokens/billing-basics.html"
        zh_url = "https://lingxi-fur.github.io/tokens/zh/billing-basics.html"
        self.assertIn(en_url, locations)
        self.assertIn(zh_url, locations)
        self.assertIn(en_url, alternates)
        self.assertIn(zh_url, alternates)

    def test_nine_sources_and_ccr_are_documented_bilingually(self):
        required_docs = (
            ROOT / "README.md",
            ROOT / "README.zh-CN.md",
            DOCS / "index.html",
            DOCS / "zh" / "index.html",
            DOCS / "data-and-privacy.html",
            DOCS / "zh" / "data-and-privacy.html",
            DOCS / "cli.html",
            DOCS / "zh" / "cli.html",
        )
        for path in required_docs:
            text = path.read_text(encoding="utf-8")
            with self.subTest(doc=str(path.relative_to(ROOT))):
                self.assertIn("ccr", text)
                self.assertIn("TOKENS_CCR_DB", text)
                self.assertIn("TOKENS_CCR_INCLUDE_ANTHROPIC", text)
                self.assertIn("Claude Code Router", text)

        for path in (
            ROOT / "README.md",
            DOCS / "index.html",
            DOCS / "data-and-privacy.html",
            DOCS / "cli.html",
        ):
            text = path.read_text(encoding="utf-8")
            with self.subTest(stale_en=str(path.relative_to(ROOT))):
                self.assertNotIn("8 auto-discovered tools", text)
                self.assertNotIn("Eight AI coding tools", text)
                self.assertNotIn("8 sources &amp; doctor", text)

        for path in (
            ROOT / "README.zh-CN.md",
            DOCS / "zh" / "index.html",
            DOCS / "zh" / "data-and-privacy.html",
            DOCS / "zh" / "cli.html",
        ):
            text = path.read_text(encoding="utf-8")
            with self.subTest(stale_zh=str(path.relative_to(ROOT))):
                self.assertNotIn("8 个自动发现工具", text)
                self.assertNotIn("八个 AI 编程工具", text)
                self.assertNotIn("八类来源", text)
                self.assertNotIn("六种来源格式", text)

        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("Claude Code Router", pyproject)
        self.assertIn('"claude-code-router"', pyproject)
        self.assertIn('"token-tracker"', pyproject)

    def test_wave51_to_56_cli_surface_is_documented_bilingually(self):
        expected_tokens = (
            "alerts",
            "doctor --ccr",
            "doctor --paths",
            "quota --route",
            "compare --mix",
            "digest --compare",
            "audit --cache-roi",
            "watch --summary",
            "pricing override diff",
        )
        for path in (
            ROOT / "README.md",
            ROOT / "README.zh-CN.md",
            DOCS / "cli.html",
            DOCS / "zh" / "cli.html",
        ):
            text = path.read_text(encoding="utf-8")
            for token in expected_tokens:
                with self.subTest(doc=str(path.relative_to(ROOT)), token=token):
                    if token == "quota --route" and path.parent in (DOCS, DOCS / "zh"):
                        self.assertIn("--route [--exclude TOOLS]", text)
                    elif token == "compare --mix" and path.parent in (DOCS, DOCS / "zh"):
                        self.assertIn("--mix MODEL=WEIGHT", text)
                    elif token == "digest --compare" and path.parent in (DOCS, DOCS / "zh"):
                        self.assertIn("--compare", text)
                    elif token == "watch --summary" and path.parent in (DOCS, DOCS / "zh"):
                        self.assertIn("--summary", text)
                    else:
                        self.assertIn(token, text)

        for path in (ROOT / "README.md", ROOT / "README.zh-CN.md"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("tokens mcp v3 ", text)
            self.assertNotIn("tokens mcp v3（", text)

        en_privacy = (DOCS / "data-and-privacy.html").read_text(encoding="utf-8")
        zh_privacy = (DOCS / "zh" / "data-and-privacy.html").read_text(encoding="utf-8")
        self.assertNotIn("Both SQLite sources", en_privacy)
        self.assertIn("All three SQLite sources", en_privacy)
        self.assertIn("tokens alerts", en_privacy)
        self.assertNotIn("两个 SQLite 来源", zh_privacy)
        self.assertIn("三个 SQLite 来源", zh_privacy)
        self.assertIn("tokens alerts", zh_privacy)

        zh_cli = (DOCS / "zh" / "cli.html").read_text(encoding="utf-8")
        self.assertNotIn("共十九种模式", zh_cli)
        self.assertIn("共三十种模式", zh_cli)


if __name__ == "__main__":
    unittest.main()
