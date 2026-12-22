from tests import _hermetic  # noqa: F401
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]

SRC = ROOT / "src"

import sys
sys.path.insert(0, str(SRC))

import tokens_cli
from tokens_cli import readers


class ReadersTests(unittest.TestCase):
    def test_budget_helpers_reuse_a_known_record_size(self):
        record = {"ts": "2026-11-19T00:00:00Z"}
        sizes = {id(record): 123}
        with mock.patch.object(readers, "_record_retained_bytes",
                               side_effect=AssertionError("size must be reused")):
            out = []
            readers._extend_records(out, [record], 0, sizes)
        self.assertEqual([record], out)
        self.assertEqual(123, readers._record_size(record, sizes))
        # A missing entry falls back to the encoder.
        self.assertGreater(readers._record_size({}, {}), 0)
    def test_session_title_uses_supplied_index_without_glob(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session-a.jsonl"
            path.write_text(
                json.dumps({
                    "type": "user",
                    "message": {"content": "请优化这个性能热点\n第二行"},
                }) + "\n",
                encoding="utf-8",
            )
            with mock.patch("tokens_cli.readers.glob.glob") as glob_fn:
                title = tokens_cli.readers.session_title(
                    "session-a",
                    session_index={"session-a": str(path)},
                )
            glob_fn.assert_not_called()
            self.assertEqual("请优化这个性能热点", title)

    def test_build_session_index_maps_jsonl_stems_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "a" / "session-a.jsonl"
            second = root / "b" / "session-b.jsonl"
            first.parent.mkdir()
            second.parent.mkdir()
            first.write_text("", encoding="utf-8")
            second.write_text("", encoding="utf-8")
            with mock.patch.object(tokens_cli.readers.config, "CLAUDE_PROJECTS", tmp):
                index = tokens_cli.readers.build_session_index()
            self.assertEqual(str(first), index["session-a"])
            self.assertEqual(str(second), index["session-b"])

    def test_safe_to_parse_rejects_symlink_and_oversized_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "target.jsonl"
            target.write_text("{}\n", encoding="utf-8")
            link = root / "link.jsonl"
            link.symlink_to(target)
            self.assertFalse(tokens_cli.readers._safe_to_parse(str(link), os.stat(link)))
            fake = mock.Mock(st_mode=stat.S_IFREG, st_size=tokens_cli.readers.MAX_FILE_BYTES + 1)
            self.assertFalse(tokens_cli.readers._safe_to_parse(str(target), fake))

    def test_cache_writer_uses_private_compact_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "records-v4.json"
            with mock.patch.object(readers.config, "CACHE_DIR", tmp), \
                    mock.patch.object(readers.config, "CACHE_FILE", str(cache_file)):
                readers._save_cache({"claude::x": {"key": "1|2", "records": []}})
            text = cache_file.read_text(encoding="utf-8")
            self.assertNotIn(": ", text)
            self.assertNotIn(", ", text)
            self.assertEqual(readers.CACHE_VERSION, json.loads(text)["_v"])
            if os.name == "posix":
                self.assertEqual(0o600, stat.S_IMODE(cache_file.stat().st_mode))
            self.assertEqual([cache_file], list(Path(tmp).iterdir()))


class CacheWriterCapabilityTests(unittest.TestCase):
    def assert_cache_write(self, capability, *, failure=None):
        """Exercise real temp/replace/cleanup with only OS capabilities mocked."""
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "records.json"
            old = b'{"old":true}'
            cache.write_bytes(old)
            created = []
            real_mkstemp, real_replace = tempfile.mkstemp, os.replace

            def mkstemp(*args, **kwargs):
                result = real_mkstemp(*args, **kwargs)
                created.append(result)
                return result

            def replace(source, destination):
                self.assertEqual(old, cache.read_bytes(), "replace must be atomic")
                if failure == "replace":
                    raise OSError("synthetic-replace-failure")
                real_replace(source, destination)

            chmod = mock.Mock(side_effect=OSError("synthetic-fchmod-failure")
                              if failure == "fchmod" else None)

            class CapabilityOS:
                def __getattr__(self, name):
                    if name == "fchmod":
                        if capability == "missing":
                            raise AttributeError(name)
                        return chmod if capability == "callable" else None
                    return getattr(os, name)

            with mock.patch.object(readers.config, "CACHE_DIR", tmp), \
                    mock.patch.object(readers.config, "CACHE_FILE", str(cache)), \
                    mock.patch.object(readers.tempfile, "mkstemp", side_effect=mkstemp), \
                    mock.patch.object(os, "replace", side_effect=replace) as replacing, \
                    mock.patch.object(readers, "MAX_CACHE_BYTES", 1 if failure == "budget"
                                      else readers.MAX_CACHE_BYTES), \
                    mock.patch.object(readers, "os", CapabilityOS()):
                result = readers._save_cache({"synthetic": {"records": []}})
            self.assertEqual(1, len(created))
            fd, temporary = created[0]
            if capability == "callable":
                chmod.assert_called_once_with(fd, 0o600)
            else:
                chmod.assert_not_called()
            self.assertFalse(Path(temporary).exists())
            with self.assertRaises(OSError):
                os.fstat(fd)
            self.assertEqual([cache], list(Path(tmp).iterdir()))
            if failure:
                self.assertIs(result, False)
                self.assertEqual(old, cache.read_bytes())
                if failure in ("fchmod", "budget"):
                    replacing.assert_not_called()
            else:
                self.assertIs(result, True)
                replacing.assert_called_once()
                self.assertEqual({"synthetic": {"records": []}, "_v": readers.CACHE_VERSION},
                                 json.loads(cache.read_text(encoding="utf-8")))

    def test_cache_writer_calls_available_fchmod(self):
        self.assert_cache_write("callable")

    def test_cache_writer_succeeds_without_fchmod(self):
        self.assert_cache_write("missing")

    def test_cache_writer_ignores_noncallable_fchmod(self):
        self.assert_cache_write("noncallable")

    def test_fchmod_oserror_preserves_old_cache_and_closes_and_removes_temp(self):
        self.assert_cache_write("callable", failure="fchmod")

    def test_replace_oserror_preserves_old_cache_and_closes_and_removes_temp(self):
        self.assert_cache_write("missing", failure="replace")

    def test_budget_failure_without_fchmod_preserves_old_cache_and_cleans_up(self):
        self.assert_cache_write("missing", failure="budget")


class TimezoneCacheTests(unittest.TestCase):
    def test_cache_json_chunks_are_byte_identical_to_one_shot_dumps(self):
        cache = {
            "_v": 8,
            "/p/a.jsonl": {"sig": [1, 2.5, None], "records": [
                {"model": "模型", "input": 1, "billing": {"reasons": []}}]},
            "/p/b \"q\".jsonl": {"records": []},
        }
        expected = json.dumps(cache, ensure_ascii=False, separators=(",", ":"),
                              allow_nan=False)
        self.assertEqual(expected, "".join(readers._iter_cache_json(cache)))
        self.assertEqual("{}", "".join(readers._iter_cache_json({})))
        with self.assertRaises(ValueError):
            "".join(readers._iter_cache_json({"x": float("nan")}))

    def test_cache_write_over_budget_keeps_previous_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "records.json"
            cache_file.write_text("old", encoding="utf-8")
            with mock.patch.object(readers.config, "CACHE_DIR", tmp), \
                    mock.patch.object(readers.config, "CACHE_FILE", str(cache_file)), \
                    mock.patch.object(readers, "MAX_CACHE_BYTES", 64):
                ok = readers._save_cache({"/p": {"records": ["x" * 200]}})
            self.assertFalse(ok)
            self.assertEqual("old", cache_file.read_text(encoding="utf-8"))
            self.assertEqual(["records.json"], sorted(os.listdir(tmp)))

    def test_cache_roundtrip_preserves_records_exactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            projects = root / "projects"
            cache_dir = root / "cache"
            projects.mkdir()
            cache_dir.mkdir()
            path = projects / "session.jsonl"
            event = {
                "type": "assistant", "timestamp": "2026-11-10T10:00:00Z",
                "sessionId": "synthetic", "cwd": "/synthetic",
                "message": {"id": "msg-1", "model": "claude-opus-5.5",
                            "usage": {"input_tokens": 7, "output_tokens": 3,
                                      "cache_read_input_tokens": 2,
                                      "cache_creation_input_tokens": 1}},
            }
            path.write_text(json.dumps(event) + "\n", encoding="utf-8")
            cache_file = cache_dir / "records-v8.json"
            with mock.patch.object(readers.config, "CLAUDE_PROJECTS", str(projects)), \
                    mock.patch.object(readers.config, "CACHE_DIR", str(cache_dir)), \
                    mock.patch.object(readers.config, "CACHE_FILE", str(cache_file)), \
                    mock.patch.object(readers.config, "CCR_ROUTER_FILE",
                                      str(root / "missing-router.js")):
                cold = readers.read_all(sources=["claude"], use_cache=True)
                warm = readers.read_all(sources=["claude"], use_cache=True)
        self.assertEqual(cold, warm)
        self.assertEqual(1, len(cold))
        self.assertEqual(13, cold[0]["total"])

    def test_cache_reparses_for_timezone_and_preserves_hits_within_zone(self):
        from zoneinfo import ZoneInfo

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.log"
            path.write_text("synthetic", encoding="utf-8")
            cache_file = Path(tmp) / "records.json"
            parse = mock.Mock(side_effect=lambda _: [{
                "source": "gemini",
                "ts": "2026-10-18T20:00:00Z",
                "date": readers._to_local_date("2026-10-18T20:00:00Z"),
                "model": "glm-5.3-flash",
                "input": 1, "output": 2, "cache_read": 0, "cache_write": 0,
                "total": 3, "session": "synthetic-session",
                "billing": readers._gemini_billing({
                    "input": 1, "output": 2, "cached": 0,
                    "thoughts": 0, "total": 3,
                }),
            }])
            with mock.patch.object(readers.config, "CACHE_DIR", tmp), \
                    mock.patch.object(readers.config, "CACHE_FILE", str(cache_file)), \
                    mock.patch.object(readers, "_ccr_signature", return_value=None), \
                    mock.patch.dict(readers.SOURCES, {"gemini": (lambda: [str(path)], parse)}, clear=True):
                with mock.patch.object(readers.config, "TZ", ZoneInfo("UTC")):
                    self.assertEqual("2026-10-18", readers.read_all()[0]["date"])
                    self.assertEqual("2026-10-18", readers.read_all()[0]["date"])
                    self.assertEqual(1, parse.call_count)
                with mock.patch.object(readers.config, "TZ", ZoneInfo("Asia/Shanghai")):
                    self.assertEqual("2026-10-19", readers.read_all()[0]["date"])
                    self.assertEqual("2026-10-19", readers.read_all()[0]["date"])
                    self.assertEqual(2, parse.call_count)
                    cache = json.loads(cache_file.read_text(encoding="utf-8"))
                    self.assertEqual("Asia/Shanghai", cache["_timezone"])
                    del cache["_timezone"]
                    cache_file.write_text(json.dumps(cache), encoding="utf-8")
                    self.assertEqual("2026-10-19", readers.read_all()[0]["date"])
                    self.assertEqual(3, parse.call_count)

                with mock.patch.object(readers.config, "TZ", readers.config._SYSTEM_LOCAL_TIMEZONE):
                    readers.read_all()
                    readers.read_all()
                    self.assertEqual(5, parse.call_count)

    def test_uncached_read_never_loads_or_writes_cache(self):
        with mock.patch.object(readers, "_load_cache") as load, \
                mock.patch.object(readers, "_save_cache") as save, \
                mock.patch.object(readers, "_ccr_signature", return_value=None), \
                mock.patch.dict(readers.SOURCES, {"synthetic": (lambda: [], mock.Mock())}, clear=True):
            self.assertEqual([], readers.read_all(use_cache=False))
            load.assert_not_called()
            save.assert_not_called()

    def test_timezone_rebuild_does_not_reuse_other_source_dates(self):
        from zoneinfo import ZoneInfo

        with tempfile.TemporaryDirectory() as tmp:
            paths = {source: Path(tmp) / (source + ".log") for source in ("first", "second")}
            for path in paths.values():
                path.write_text("synthetic", encoding="utf-8")
            parses = {
                source: mock.Mock(side_effect=lambda _, model=source: [{
                    "date": readers._to_local_date("2026-10-18T20:00:00Z"), "model": model,
                }]) for source in paths
            }
            sources = {source: (lambda path=path: [str(path)], parses[source])
                       for source, path in paths.items()}
            with mock.patch.object(readers.config, "CACHE_DIR", tmp), \
                    mock.patch.object(readers.config, "CACHE_FILE", str(Path(tmp) / "records.json")), \
                    mock.patch.object(readers, "_ccr_signature", return_value=None), \
                    mock.patch.dict(readers.SOURCES, sources, clear=True):
                with mock.patch.object(readers.config, "TZ", ZoneInfo("UTC")):
                    self.assertEqual(2, len(readers.read_all()))
                with mock.patch.object(readers.config, "TZ", ZoneInfo("Asia/Shanghai")):
                    self.assertEqual("2026-10-19", readers.read_all(sources=["first"])[0]["date"])
                    self.assertEqual("2026-10-19", readers.read_all(sources=["second"])[0]["date"])
                    self.assertEqual([2, 2], [parse.call_count for parse in parses.values()])

    def test_system_local_fallback_never_reuses_unverifiable_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "synthetic.log"
            path.write_text("synthetic", encoding="utf-8")
            parse = mock.Mock(return_value=[{"date": "2026-10-19"}])
            with mock.patch.object(readers.config, "CACHE_DIR", tmp), \
                    mock.patch.object(readers.config, "CACHE_FILE", str(Path(tmp) / "records.json")), \
                    mock.patch.object(readers.config, "TZ", readers.config._SYSTEM_LOCAL_TIMEZONE), \
                    mock.patch.object(readers, "_ccr_signature", return_value=None), \
                    mock.patch.dict(readers.SOURCES, {"synthetic": (lambda: [str(path)], parse)}, clear=True):
                readers.read_all()
                readers.read_all()
                self.assertEqual(2, parse.call_count)


class CcrModelResolutionTests(unittest.TestCase):
    ROUTER_JS = """module.exports = async function router(req, config) {
  const model = req.body.model || '';
  if (model.includes('direct-x')) {
    return 'provider-a,direct-x';
  }
  if (
    model.includes('request-y') ||
    model.includes('request-y-legacy')
  ) {
    return 'provider-b,backend-y';
  }
  if (model.includes('haiku')) { return 'provider-c,backend-small'; }
  if (model.includes('sonnet')) { return 'provider-a,backend-balanced'; }
  if (model.includes('opus')) {
    return 'provider-a,backend-large';
  }
  return null;
};
"""

    def setUp(self):
        readers._ccr_rules_cache = ("", [])

    def tearDown(self):
        readers._ccr_rules_cache = ("", [])

    def _router_at(self, tmp, text=None):
        path = Path(tmp) / "custom-router.js"
        path.write_text(text if text is not None else self.ROUTER_JS, encoding="utf-8")
        return mock.patch.object(readers.config, "CCR_ROUTER_FILE", str(path))

    def test_parse_ccr_rules_keeps_order_and_merges_multi_needle(self):
        rules = readers._parse_ccr_rules(self.ROUTER_JS)
        self.assertEqual([
            ("direct-x", "direct-x"),
            ("request-y", "backend-y"),
            ("request-y-legacy", "backend-y"),
            ("haiku", "backend-small"),
            ("sonnet", "backend-balanced"),
            ("opus", "backend-large"),
        ], rules)

    def test_parse_ccr_rules_captures_every_alias_on_one_line(self):
        text = """if (model.includes('request-a') || model.includes('request-a-old')) {
  return 'provider-a,backend-a';
}
if (model.includes(\"request-b\") || model.includes('request-b-old')) { return 'provider-b,backend-b'; }
"""
        self.assertEqual([
            ("request-a", "backend-a"),
            ("request-a-old", "backend-a"),
            ("request-b", "backend-b"),
            ("request-b-old", "backend-b"),
        ], readers._parse_ccr_rules(text))

    def test_unsupported_return_clears_pending_needles(self):
        router = """if (model.includes('sonnet')) return 'glm-5.3';
if (model.includes('multi-comma')) return 'provider-a,backend-x,unexpected';
if (model.includes('opus')) return 'provider-a,backend-x';
if (model.includes('haiku')) return null;
if (model.includes('direct-x')) return 'provider-a,direct-x';
"""
        self.assertEqual([
            ("opus", "backend-x"),
            ("direct-x", "direct-x"),
        ], readers._parse_ccr_rules(router))

    def test_resolve_uses_matching_local_router_rule(self):
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
            self.assertEqual("backend-large", readers._resolve_model("claude-opus-5"))
            self.assertEqual("backend-small", readers._resolve_model("claude-haiku-4-5"))
            self.assertEqual("backend-balanced", readers._resolve_model("sonnet"))

    def test_resolve_preserves_model_when_router_missing_or_unmatched(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing.js")
            with mock.patch.object(readers.config, "CCR_ROUTER_FILE", missing):
                self.assertEqual("claude-opus-5", readers._resolve_model("claude-opus-5"))
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
            self.assertEqual("claude-unknown-5", readers._resolve_model("claude-unknown-5"))
            self.assertEqual("backend-unlisted", readers._resolve_model("backend-unlisted"))

    def test_resolve_preserves_router_backend_even_when_name_looks_like_tier(self):
        router = """if (model.includes('opus')) { return 'provider-a,claude-sonnet-backend'; }
if (model.includes('sonnet')) { return 'provider-b,backend-balanced'; }
"""
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp, router):
            self.assertEqual("claude-sonnet-backend", readers._resolve_model("claude-sonnet-backend"))
            self.assertEqual("claude-opus-backend", readers._resolve_model("claude-opus-backend"))
            self.assertEqual("claude-sonnet-backend", readers._resolve_model("claude-opus-5"))

    @staticmethod
    def _alias_event(mid="m1", model="claude-opus-5-5", tokens=7):
        return {
            "type": "assistant",
            "timestamp": "2026-10-20T10:00:00Z",
            "sessionId": "synthetic-session",
            "cwd": "/synthetic/project",
            "message": {"id": mid, "model": model, "usage": {
                "input_tokens": tokens, "output_tokens": 3,
                "cache_read_input_tokens": 2, "cache_creation_input_tokens": 1,
            }},
        }

    def test_claude_record_keeps_request_model_and_resolved_backend(self):
        router = "if (model.includes('opus')) { return 'zhipu,glm-5.3'; }\n"
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp, router):
            parsed = readers._claude_event_record(self._alias_event())
        self.assertEqual("glm-5.3", parsed[0]["model"])
        self.assertEqual("claude-opus-5-5", parsed[0]["request_model"])
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing.js")
            with mock.patch.object(readers.config, "CCR_ROUTER_FILE", missing):
                parsed = readers._claude_event_record(self._alias_event())
        self.assertEqual("claude-opus-5-5", parsed[0]["model"])
        self.assertEqual("claude-opus-5-5", parsed[0]["request_model"])

    def test_claude_request_model_does_not_change_dedup(self):
        router = "if (model.includes('opus')) { return 'zhipu,glm-5.3'; }\n"
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp, router):
            alias = readers._claude_event_record(self._alias_event())
            literal = readers._claude_event_record(self._alias_event(model="glm-5.3"))
        # Same message id under the alias and its backend dedup to one record.
        self.assertEqual(alias[2], literal[2])
        # The fallback key stays anchored on the resolved backend name.
        no_id = self._alias_event()
        del no_id["message"]["id"]
        parsed = None
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp, router):
            parsed = readers._claude_event_record(no_id)
        record, dkey, key_tag = parsed
        self.assertEqual(["fallback", key_tag[1]], key_tag)
        self.assertEqual("glm-5.3", dkey[1])
        self.assertEqual("claude-opus-5-5", record["request_model"])

    def test_cached_claude_records_require_request_model_string(self):
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
            parsed = readers._claude_event_record(self._alias_event())
        record = dict(parsed[0])
        self.assertTrue(readers._cached_records_valid([record], "claude"))
        missing = dict(record)
        del missing["request_model"]
        self.assertFalse(readers._cached_records_valid([missing], "claude"))
        bad_type = dict(record)
        bad_type["request_model"] = 7
        self.assertFalse(readers._cached_records_valid([bad_type], "claude"))
        # Non-claude sources never carry the field.
        evidence = {name: 0 for name in readers._GEMINI_BILLING_KEYS}
        gemini = {"source": "gemini", "ts": "2026-10-20T10:00:00Z", "date": "2026-10-20",
                  "model": "gem", "input": 1, "output": 2, "cache_read": 0,
                  "cache_write": 0, "total": 3, "session": "s1",
                  "billing": readers._gemini_billing(evidence)}
        self.assertTrue(readers._cached_records_valid([gemini], "gemini"))

    def test_ccr_hex_alias_resolves_to_encoded_backend(self):
        # settings.json 的 "anthropic/claude-ccr-<hex>" 请求名：hex 编码真实
        # 后端 "provider/glm-model"。解析应解出后缀并按 backend 名返回，
        # request_model 保留原始编码名。hex 解码独立于路由规则存在。
        encoded = "anthropic/claude-ccr-h" + "7a686970752f676c6d2d352e332d666c617368"
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp, ""):
            resolved = readers._resolve_model(encoded)
            plain = readers._resolve_model("claude-opus-5-5")
        # provider 前缀剥除：同一物理后端与历史裸名身份合一，避免容量溢出 other。
        self.assertEqual("glm-5.3-flash", resolved)
        # 非 hex 后缀 / 非该前缀不适用；无规则时 tier 名原样。
        self.assertEqual("anthropic/claude-ccr-hnothex", readers._resolve_model("anthropic/claude-ccr-hnothex"))
        self.assertEqual("claude-opus-5-5", plain)

    def test_ccr_hex_alias_strips_provider_prefix_to_bare_name(self):
        # 多形态 "provider/name" 解码值统一剥到裸名；无斜杠或斜杠结尾不变形。
        cases = {
            "7a686970752f676c6d2d352e332d666c617368": "glm-5.3-flash",  # zhipu/glm-5.3-flash
            "7a686970752f676c6d2d352e33": "glm-5.3",                    # zhipu/glm-5.3
            "7a6967752f636c617564652d6f7075732d352e35": "claude-opus-5.5",  # zigu/claude-opus-5.5
            "676c6d2d352e332d666c617368": "glm-5.3-flash",              # 无前缀原样
        }
        for blob, expected in cases.items():
            self.assertEqual(expected, readers._ccr_hex_backend("anthropic/claude-ccr-h" + blob))
        self.assertIsNone(readers._ccr_hex_backend("anthropic/claude-ccr-h7a686970752f"))  # "zhipu/" 剥后为空

    def test_ccr_hex_record_roundtrip_and_dedup_shape(self):
        encoded = "anthropic/claude-ccr-h" + "7a686970752f676c6d2d352e332d666c617368"
        event = {
            "type": "assistant",
            "timestamp": "2026-11-04T10:00:00.000Z",
            "sessionId": "hex-alias-session",
            "cwd": "/synthetic/hex",
            "requestId": "req_hex_1",
            "message": {
                "model": encoded,
                "id": "msg_hex_1",
                "usage": {
                    "input_tokens": 3,
                    "output_tokens": 4,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                },
            },
        }
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
            record, dkey, key_tag = readers._claude_event_record(event)
        self.assertEqual("glm-5.3-flash", record["model"])
        self.assertEqual(encoded, record["request_model"])
        # 有 message.id 时去重按 id;dkey[1] 只在 fallback 才是模型名。
        self.assertEqual(["id", "msg_hex_1"], key_tag)
        del event["message"]["id"]
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
            record, dkey, key_tag = readers._claude_event_record(event)
        self.assertEqual(["fallback", key_tag[1]], key_tag)
        # fallback 去重键用解析后的 backend 名（provider 前缀已剥）。
        self.assertEqual("glm-5.3-flash", dkey[1])

    def _tier_event(self, request_id, message_id, model="claude-opus-5-5"):
        return {
            "type": "assistant",
            "timestamp": "2026-11-10T02:00:00.000Z",
            "sessionId": "native-session",
            "cwd": "/synthetic/native",
            "requestId": request_id,
            "message": {
                "model": model,
                "id": message_id,
                "usage": {"input_tokens": 5, "output_tokens": 7,
                          "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
            },
        }

    def test_anthropic_native_record_is_not_rewritten_by_current_router(self):
        # 路由文件写着 opus → backend-large，但这条记录有 Anthropic 原生
        # requestId 与 message.id：它是直连 Opus，不能被追溯改写成路由后端。
        event = self._tier_event("req_011CVsyntheticRequest01", "msg_01AbCdEfGhIjKlMnOpQrStUv")
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
            record, _, _ = readers._claude_event_record(event)
        self.assertEqual("claude-opus-5.5", record["model"])
        self.assertEqual("claude-opus-5-5", record["request_model"])

    def test_router_still_resolves_tier_alias_without_native_evidence(self):
        cases = [
            (None, "msg_01AbCdEfGhIjKlMnOpQrStUv"),        # 无 requestId（CCR 转发）
            ("req_011CVsyntheticRequest01", "a1b2c3d4-uuid-like-message-id"),  # 非原生 id
            ("req_011CVsyntheticRequest01", None),          # 缺 message.id
            ("other-request", "msg_01AbCdEfGhIjKlMnOpQrStUv"),
        ]
        for request_id, message_id in cases:
            with self.subTest(request_id=request_id, message_id=message_id):
                event = self._tier_event(request_id, message_id)
                with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
                    record, _, _ = readers._claude_event_record(event)
                self.assertEqual("backend-large", record["model"])

    def test_native_model_identity_normalizes_versions_only(self):
        self.assertEqual("claude-opus-5.5", readers._native_model_identity("claude-opus-5-5"))
        self.assertEqual("claude-haiku-4.5", readers._native_model_identity("claude-haiku-4-5-20251001"))
        self.assertEqual("claude-opus-5", readers._native_model_identity("claude-opus-5"))
        self.assertEqual("claude-sonnet-5", readers._native_model_identity("claude-sonnet-5"))
        self.assertEqual("glm-5.3", readers._native_model_identity("glm-5.3"))

    def test_native_evidence_survives_file_projection(self):
        # 全部 Claude 行都经流式投影器；投影若丢 requestId，直连判定会静默失效。
        native = self._tier_event("req_011CVsyntheticRequest01", "msg_01AbCdEfGhIjKlMnOpQrStUv")
        routed = self._tier_event(None, "msg_02AbCdEfGhIjKlMnOpQrStUv")
        del routed["requestId"]
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp):
            path = Path(tmp) / "session.jsonl"
            path.write_text(json.dumps(native) + "\n" + json.dumps(routed) + "\n", encoding="utf-8")
            state = readers._claude_parse_state(str(path))
        records = state[0] if isinstance(state, tuple) else state["records"]
        self.assertEqual(["claude-opus-5.5", "backend-large"], [r["model"] for r in records])

    def test_gemini_and_codex_models_are_not_resolved_through_claude_router(self):
        router = """if (model.includes('sonnet')) { return 'provider-a,backend-balanced'; }
if (model.includes('opus')) { return 'provider-b,backend-large'; }
"""
        with tempfile.TemporaryDirectory() as tmp, self._router_at(tmp, router):
            gemini_log = Path(tmp) / "gemini.json"
            gemini_log.write_text(json.dumps({
                "sessionId": "synthetic-gemini",
                "messages": [{
                    "type": "gemini",
                    "model": "gemini-sonnet-research",
                    "timestamp": "2026-07-01T00:00:00Z",
                    "tokens": {"input": 1, "output": 2, "total": 3},
                }],
            }), encoding="utf-8")
            codex_log = Path(tmp) / "codex.jsonl"
            codex_log.write_text("\n".join([
                json.dumps({
                    "type": "event_msg",
                    "payload": {"type": "turn_context", "model": "codex-opus-compatible"},
                }),
                json.dumps({
                    "type": "event_msg",
                    "timestamp": "2026-07-01T00:00:00Z",
                    "payload": {
                        "type": "token_count",
                        "info": {"last_token_usage": {
                            "input_tokens": 1,
                            "output_tokens": 2,
                            "total_tokens": 3,
                        }},
                    },
                }),
            ]) + "\n", encoding="utf-8")

            self.assertEqual("gemini-sonnet-research", readers.gemini_parse(gemini_log)[0]["model"])
            self.assertEqual("codex-opus-compatible", readers.codex_parse(codex_log)[0]["model"])

    def test_gemini_project_folder_recovers_cwd_without_guessing(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".gemini"
            tmpdir = root / "tmp"
            tmpdir.mkdir(parents=True)
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (root / "projects.json").write_text(json.dumps({
                "projects": {str(repo): "myproj", "/missing/project": "gone"}}),
                encoding="utf-8")

            def write(folder, name):
                chats = tmpdir / folder / "chats"
                chats.mkdir(parents=True)
                path = chats / name
                path.write_text(json.dumps({
                    "sessionId": "session-" + folder[:6],
                    "messages": [{
                        "type": "gemini", "model": "gemini-test",
                        "timestamp": "2026-07-01T00:00:00Z",
                        "tokens": {"input": 1, "output": 1, "total": 2},
                    }],
                }), encoding="utf-8")
                return path

            hashed = hashlib.sha256(str(repo).encode()).hexdigest()
            by_hash = write(hashed, "session-a.json")
            by_name = write("myproj", "session-b.json")
            unknown = write("f" * 64, "session-c.json")
            with mock.patch.object(readers.config, "GEMINI_TMP", str(tmpdir)), \
                    mock.patch.object(readers, "_GEMINI_PROJECT_CACHE", (None, {})):
                first = readers.gemini_parse_state(str(by_hash))[0][0]
                second = readers.gemini_parse_state(str(by_name))[0][0]
                third = readers.gemini_parse_state(str(unknown))[0][0]
            self.assertEqual(str(repo), first["cwd"])
            self.assertEqual(str(repo), second["cwd"])
            self.assertNotIn("cwd", third)

    def test_gemini_jsonl_dedup_subagent_and_legacy_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".gemini"
            tmpdir = root / "tmp"
            tmpdir.mkdir(parents=True)
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (root / "projects.json").write_text(
                json.dumps({"projects": {str(repo): "myproj"}}),
                encoding="utf-8",
            )
            chats = tmpdir / "myproj" / "chats"
            chats.mkdir(parents=True)

            # 1. Migrated pair: session-migrated.json + session-migrated.jsonl coexist.
            #    gemini_files() must keep only .jsonl so turns are not double-counted.
            legacy_migrated = chats / "session-migrated.json"
            legacy_migrated.write_text(json.dumps({
                "sessionId": "sess-1",
                "messages": [{
                    "id": "m1",
                    "type": "gemini",
                    "model": "gemini-2.5-pro",
                    "timestamp": "2026-07-01T00:00:00Z",
                    "tokens": {"input": 100, "output": 20, "cached": 50, "thoughts": 10, "total": 180},
                }],
            }), encoding="utf-8")

            migrated_jsonl = chats / "session-migrated.jsonl"
            migrated_jsonl.write_text("\n".join([
                json.dumps({"sessionId": "sess-1", "projectHash": "h1",
                            "startTime": "2026-07-01T00:00:00Z"}),
                json.dumps({"id": "u1", "type": "user",
                            "timestamp": "2026-07-01T00:00:00Z", "content": "hi"}),
                # Initial write before recordMessageTokens attaches tokens.
                json.dumps({"id": "m1", "type": "gemini", "model": "gemini-2.5-pro",
                            "timestamp": "2026-07-01T00:00:00Z", "tokens": None}),
                # recordMessageTokens appends same id with tokens.
                json.dumps({"id": "m1", "type": "gemini", "model": "gemini-2.5-pro",
                            "timestamp": "2026-07-01T00:00:00Z",
                            "tokens": {"input": 100, "output": 20, "cached": 50, "thoughts": 10, "total": 180}}),
                # recordToolCalls appends same id again; must NOT double-count.
                json.dumps({"id": "m1", "type": "gemini", "model": "gemini-2.5-pro",
                            "timestamp": "2026-07-01T00:00:00Z",
                            "tokens": {"input": 100, "output": 20, "cached": 50, "thoughts": 10, "total": 180},
                            "toolCalls": [{"id": "tc1", "name": "read_file"}]}),
                # Second turn followed by $rewindTo and $patch(removeIds) — billed usage stays.
                json.dumps({"id": "m2", "type": "gemini", "model": "gemini-2.5-flash",
                            "timestamp": "2026-07-01T00:05:00Z",
                            "tokens": {"input": 40, "output": 10, "cached": 0, "total": 50}}),
                json.dumps({"$rewindTo": "m2"}),
                json.dumps({"$patch": {"removeIds": ["m1"]}}),
                json.dumps({"$set": {"sessionId": "sess-1-resumed"}}),
            ]) + "\n", encoding="utf-8")

            # 2. Unmigrated legacy .json session stays discovered.
            legacy_only = chats / "session-old.json"
            legacy_only.write_text(json.dumps({
                "sessionId": "sess-old",
                "messages": [{
                    "type": "gemini",
                    "model": "gemini-2.5-flash",
                    "timestamp": "2026-07-01T01:00:00Z",
                    "tokens": {"input": 10, "output": 5, "cached": 0, "total": 15},
                }],
            }), encoding="utf-8")

            # 3. Subagent session nested at chats/<parentId>/<subId>.jsonl
            #    plus a legacy sibling .json that must be deduplicated away.
            sub_dir = chats / "sess-1"
            sub_dir.mkdir()
            sub_legacy = sub_dir / "subagent-abc.json"
            sub_legacy.write_text(json.dumps({
                "sessionId": "subagent-abc",
                "messages": [{
                    "id": "sm1", "type": "gemini", "model": "gemini-2.5-flash",
                    "timestamp": "2026-07-01T02:00:00Z",
                    "tokens": {"input": 30, "output": 12, "cached": 8, "total": 50},
                }],
            }), encoding="utf-8")
            sub_jsonl = sub_dir / "subagent-abc.jsonl"
            sub_jsonl.write_text("\n".join([
                json.dumps({"sessionId": "subagent-abc", "projectHash": "h1",
                            "kind": "subagent",
                            "subagentMetadata": {"agentName": "helper", "parentSessionId": "sess-1"}}),
                json.dumps({"id": "sm1", "type": "gemini", "model": "gemini-2.5-flash",
                            "timestamp": "2026-07-01T02:00:00Z",
                            "tokens": {"input": 30, "output": 12, "cached": 8, "total": 50}}),
            ]) + "\n", encoding="utf-8")

            # Symlinked project alias must not double-count sessions either.
            alias_proj = tmpdir / "myproj-alias"
            try:
                os.symlink(tmpdir / "myproj", alias_proj, target_is_directory=True)
            except (OSError, NotImplementedError):
                pass

            # Unrelated temp/backup files must be ignored.
            (chats / "session-migrated.jsonl.tmp-123").write_text("{}\n", encoding="utf-8")
            (chats / "session-migrated.jsonl.unreadable-999").write_text("{}\n", encoding="utf-8")

            with mock.patch.object(readers.config, "GEMINI_TMP", str(tmpdir)), \
                    mock.patch.object(readers, "_GEMINI_PROJECT_CACHE", (None, {})):
                found = readers.gemini_files()
                self.assertEqual(
                    sorted([str(migrated_jsonl), str(legacy_only), str(sub_jsonl)]),
                    found,
                )
                self.assertNotIn(str(legacy_migrated), found)
                glob_files = readers.glob.glob
                with mock.patch.object(readers.glob, "glob", side_effect=lambda pattern: sorted(
                        glob_files(pattern), key=lambda path: "myproj-alias" not in path)):
                    self.assertEqual(found, readers.gemini_files())

                recs_main, partial_main = readers.gemini_parse_state(str(migrated_jsonl))
                self.assertEqual(0, partial_main)
                self.assertEqual(2, len(recs_main))
                self.assertEqual("sess-1-resumed", recs_main[0]["session"])
                self.assertEqual(str(repo), recs_main[0]["cwd"])
                self.assertEqual(100, recs_main[0]["input"])
                self.assertEqual(30, recs_main[0]["output"])  # output 20 + thoughts 10
                self.assertEqual(50, recs_main[0]["cache_read"])
                self.assertEqual(180, recs_main[0]["total"])
                self.assertEqual(50, recs_main[1]["total"])

                recs_sub, partial_sub = readers.gemini_parse_state(str(sub_jsonl))
                self.assertEqual(0, partial_sub)
                self.assertEqual(1, len(recs_sub))
                self.assertEqual("subagent-abc", recs_sub[0]["session"])
                self.assertEqual(str(repo), recs_sub[0]["cwd"])
                self.assertEqual(50, recs_sub[0]["total"])

                all_records = readers.read_all(sources=["gemini"], use_cache=False)
                self.assertEqual(4, len(all_records))
                self.assertEqual(180 + 50 + 15 + 50, sum(r["total"] for r in all_records))

    def test_gemini_cached_included_in_input_and_total_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session-cached.json"
            path.write_text(json.dumps({
                "sessionId": "gem-cache-sess",
                "messages": [
                    {
                        "id": "m1",
                        "type": "gemini",
                        "model": "gemini-2.5-pro",
                        "timestamp": "2025-12-14T10:00:00Z",
                        "tokens": {
                            "input": 10000,
                            "output": 400,
                            "cached": 8000,
                            "thoughts": 100,
                            "tool": 0,
                            "total": 10500,
                        },
                    },
                    {
                        "id": "m2",
                        "type": "gemini",
                        "model": "gemini-2.5-pro",
                        "timestamp": "2025-12-14T10:05:00Z",
                        "tokens": {
                            "input": 5000,
                            "output": 200,
                            "cached": 4000,
                            "thoughts": 50,
                            "tool": 0,
                            "total": 0,
                        },
                    },
                ],
            }), encoding="utf-8")
            recs = readers.gemini_parse(str(path))
            self.assertEqual(2, len(recs))
            first = recs[0]
            self.assertEqual(10500, first["total"])
            self.assertFalse(first["billing"]["uncertain"])
            self.assertEqual([2000, 400, 8000, 0, 100], first["billing"]["parts"])
            parts, uncertain = readers.billing_view(first)
            self.assertFalse(uncertain)
            self.assertEqual([2000, 400, 8000, 0, 100], parts)
            # When tokens.total is omitted/0, fallback must not double-count cached.
            second = recs[1]
            self.assertEqual(5250, second["total"])
            self.assertTrue(second["billing"]["uncertain"])
            self.assertIn("total_mismatch", second["billing"]["reasons"])

    def test_pretty_model_preserves_logged_and_router_backend_names(self):
        names = (
            "glm-5.3",
            "gpt-5.6-sol",
            "deepseek-v4-pro",
            "custom-model",
        )
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(name, readers.config.pretty_model(name))
        self.assertEqual("(unknown)", readers.config.pretty_model(None))

    def test_read_all_reparses_when_router_signature_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "session-x.jsonl"
            log.write_text(json.dumps({
                "type": "assistant",
                "timestamp": "2026-07-01T00:00:00Z",
                "sessionId": "x",
                "message": {"id": "m1", "model": "claude-opus-5",
                            "usage": {"input_tokens": 1, "output_tokens": 2}},
            }) + "\n", encoding="utf-8")
            router = Path(tmp) / "custom-router.js"
            router.write_text(
                "if (model.includes('opus')) { return 'provider-a,backend-a'; }\n",
                encoding="utf-8",
            )
            cache_file = Path(tmp) / "records-test.json"
            with mock.patch.object(readers.config, "CLAUDE_PROJECTS", tmp), \
                    mock.patch.object(readers.config, "CACHE_DIR", tmp), \
                    mock.patch.object(readers.config, "CACHE_FILE", str(cache_file)), \
                    mock.patch.object(readers.config, "CCR_ROUTER_FILE", str(router)):
                first = readers.read_all(sources=["claude"], use_cache=True)
                self.assertEqual(1, len(first))
                self.assertEqual("backend-a", first[0]["model"])
                router.write_text(
                    "if (model.includes('opus')) { return 'provider-a,backend-b'; }\n",
                    encoding="utf-8",
                )
                st = router.stat()
                os.utime(router, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
                second = readers.read_all(sources=["claude"], use_cache=True)
                self.assertEqual(1, len(second))
                self.assertEqual("backend-b", second[0]["model"])
                cache = json.loads(cache_file.read_text(encoding="utf-8"))
                self.assertEqual(readers.CACHE_VERSION, cache["_v"])
                self.assertEqual(readers._ccr_signature(), cache["_router"])


class SessionTitleSanitizeTests(unittest.TestCase):
    def test_keeps_normal_chinese_and_english_titles(self):
        cases = (
            "请优化这个性能热点",
            "Fix the flaky login test",
            "重构 dashboard_payload 聚合逻辑",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual(raw, readers.sanitize_session_title(raw))

    def test_rejects_continuation_summary_and_system_envelopes(self):
        cases = (
            "This session is being continued from a previous conversation that ran out of context.",
            "以下是对话的摘要\n用户想要重构模块",
            "会话摘要如下：…",
            "<system-reminder>ignore</system-reminder>",
            "<task-notification>do something</task-notification>",
            "{{command output}}",
            "Caveat: The messages below were generated by the user",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual("", readers.sanitize_session_title(raw))

    def test_rejects_pure_path_id_and_code_block(self):
        cases = (
            "/synthetic/project/src/parser.py",
            "C:\\synthetic\\project\\main.py",
            "~/code/tokens",
            "550e8400-e29b-41d4-a716-446655440000",
            "deadbeefdeadbeef1",
            "```python\nprint(1)\n```",
            "$ git status",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual("", readers.sanitize_session_title(raw))

    def test_rejects_short_filler_instructions(self):
        cases = ("继续", "好的", "嗯", "next", "continue", "ok", "thanks")
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual("", readers.sanitize_session_title(raw))

    def test_uses_first_line_only_and_caps_length(self):
        self.assertEqual("优化性能", readers.sanitize_session_title("优化性能\n第二行无关内容"))
        long_title = "重构" + "模" * 200
        self.assertEqual(readers.TITLE_MAX_LEN, len(readers.sanitize_session_title(long_title)))

    def test_empty_and_none_input(self):
        self.assertEqual("", readers.sanitize_session_title(""))
        self.assertEqual("", readers.sanitize_session_title(None))

    def test_non_string_input_is_safe(self):
        for raw in (42, 3.14, True, ["x"], {"a": 1}):
            with self.subTest(raw=raw):
                self.assertEqual("", readers.sanitize_session_title(raw))

    def test_keeps_path_prefixed_task_description(self):
        cases = (
            "/synthetic/project/app.py 这个函数为什么报错",
            "C:\\proj\\app.py 为什么崩溃",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual(raw, readers.sanitize_session_title(raw))

    def test_pure_path_without_description_still_rejected(self):
        for raw in ("/synthetic/project/app.py", "~/code/tokens"):
            with self.subTest(raw=raw):
                self.assertEqual("", readers.sanitize_session_title(raw))

    def test_keeps_short_task_bearing_titles(self):
        cases = ("修复登录", "Fix login", "查崩溃", "登录", "deploy")
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual(raw, readers.sanitize_session_title(raw))

    def test_rejects_system_notification_envelope_and_meta(self):
        cases = (
            "Today's date is 2026-10-09. / Environment: / [SYSTEM NOTIFICATION - NOT USER INPUT] / "
            "'This session is being continued from a previous conversation...'",
            "Today's date is 2026-10-09.",
            "[SYSTEM NOTIFICATION - NOT USER INPUT] do x",
            "Environment: darwin 27.0",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual("", readers.sanitize_session_title(raw))

    def test_rejects_short_injected_uuid(self):
        cases = ("a3a851048eaed47cb", "deadbeef", "550e8400-e29b-41d4-a716-446655440000")
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual("", readers.sanitize_session_title(raw))


class SessionTitleReadTests(unittest.TestCase):
    def _write(self, tmp, lines):
        path = Path(tmp) / "session-a.jsonl"
        path.write_text("\n".join(json.dumps(o) for o in lines) + "\n", encoding="utf-8")
        return {"session-a": str(path)}

    def test_checks_multiple_text_blocks_not_only_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = self._write(tmp, [{
                "type": "user",
                "message": {"content": [
                    {"type": "text", "text": "继续"},
                    {"type": "text", "text": "请修复支付回调超时的 bug"},
                ]},
            }])
            self.assertEqual(
                "请修复支付回调超时的 bug",
                readers.session_title("session-a", session_index=index),
            )

    def test_scans_multiple_messages_and_skips_pollution(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = self._write(tmp, [
                {"type": "user", "message": {"content": "好的"}},
                {"type": "user", "message": {"content": "/synthetic/project"}},
                {"type": "user", "message": {"content": "设计新的导入向导"}},
            ])
            self.assertEqual("设计新的导入向导", readers.session_title("session-a", session_index=index))

    def test_returns_empty_when_no_reliable_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = self._write(tmp, [
                {"type": "user", "message": {"content": "<system-reminder>x</system-reminder>"}},
                {"type": "user", "message": {"content": "继续"}},
            ])
            self.assertEqual("", readers.session_title("session-a", session_index=index))

    def test_bounded_scan_stops_on_line_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            filler = {"type": "user", "message": {"content": "继续"}}
            lines = [filler] * (readers.TITLE_SCAN_MAX_LINES + 5)
            lines.append({"type": "user", "message": {"content": "不该被读到的标题"}})
            index = self._write(tmp, lines)
            with mock.patch("tokens_cli.readers.TITLE_SCAN_MAX_LINES", 10):
                self.assertEqual("", readers.session_title("session-a", session_index=index))

    def test_bounded_scan_stops_on_byte_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            big = {"type": "user", "message": {"content": "x" * 500}}
            lines = [big] * 40 + [{"type": "user", "message": {"content": "超出字节上限的标题"}}]
            index = self._write(tmp, lines)
            with mock.patch("tokens_cli.readers.TITLE_SCAN_MAX_BYTES", 100):
                self.assertEqual("", readers.session_title("session-a", session_index=index))

    def test_byte_limit_counts_utf8_bytes_not_characters(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session-a.jsonl"
            first = json.dumps(
                {"type": "user", "message": {"content": "继续" + "模" * 20}},
                ensure_ascii=False,
            )
            second = json.dumps(
                {"type": "user", "message": {"content": "真实任务标题"}},
                ensure_ascii=False,
            )
            path.write_text(first + "\n" + second + "\n", encoding="utf-8")
            index = {"session-a": str(path)}
            char_len = len(first + "\n")
            byte_len = len((first + "\n").encode("utf-8"))
            limit = char_len + 5  # 介于字符数与 UTF-8 字节数之间
            self.assertLess(limit, byte_len)
            with mock.patch("tokens_cli.readers.TITLE_SCAN_MAX_BYTES", limit):
                self.assertEqual("", readers.session_title("session-a", session_index=index))

    def test_long_line_read_in_bounded_chunks_not_fully(self):
        # 单行上限生效：整行被 readline 上限切块后无法解析成 JSON 记录，
        # 因此得不到标题——证明未把整行一次性读入。
        with tempfile.TemporaryDirectory() as tmp:
            line = json.dumps({"type": "user", "message": {"content": "有界读取测试标题"}})
            index = self._write(tmp, [json.loads(line)])
            self.assertEqual("有界读取测试标题", readers.session_title("session-a", session_index=index))
            with mock.patch("tokens_cli.readers.MAX_LINE_BYTES", len(line) // 2):
                self.assertEqual("", readers.session_title("session-a", session_index=index))

    def test_giant_line_exhausts_budget_returns_unnamed_without_full_read(self):
        # 巨行无换行：首个分块即耗尽总预算，返回「未命名」，不读满整行。
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session-a.jsonl"
            path.write_text("x" * 50000, encoding="utf-8")  # 无换行巨行
            index = {"session-a": str(path)}
            with mock.patch("tokens_cli.readers.MAX_LINE_BYTES", 128), \
                 mock.patch("tokens_cli.readers.TITLE_SCAN_MAX_BYTES", 64):
                self.assertEqual("", readers.session_title("session-a", session_index=index))

    def test_giant_single_line_under_real_constants_returns_unnamed(self):
        # 真实常量下超 4MB 无换行行：有界读取耗尽预算即停，返回未命名。
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session-a.jsonl"
            fill = "x" * (readers.TITLE_SCAN_MAX_BYTES + 4096)
            path.write_text(fill, encoding="utf-8")
            index = {"session-a": str(path)}
            self.assertEqual("", readers.session_title("session-a", session_index=index))


if __name__ == "__main__":
    unittest.main()
