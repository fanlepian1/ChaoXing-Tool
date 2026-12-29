import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from api.storage import write_json
from api.tiku_bank import LocalBank


class BankIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_real_bank_round_trip_preserves_all_fields(self):
        source = Path(__file__).resolve().parents[1] / "tiku/bank.json"
        bank = LocalBank(source)
        expected = json.loads(source.read_text(encoding="utf-8-sig"))
        self.assertEqual(bank.load(), len(expected))
        target = self.root / source.name
        self.assertEqual(bank.save(target), str(target))
        actual = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(len(actual), len(expected))
        self.assertTrue(actual == expected, "题库写回改变了已收录的内容或条目结构")

    def test_untouched_legacy_entries_retain_original_representation(self):
        path = self.root / "bank.json"
        legacy = {
            "第一题": "A",
            "第二题": {"answer": "B", "notes": "核对过"},
            "第三题": {"answer": ["甲", "乙"]},
        }
        write_json(path, legacy)
        bank = LocalBank(path)
        self.assertEqual(bank.load(), 3)
        bank.add("新题", "D")
        bank.save()
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {**legacy, "新题": "D"})

    def test_duplicate_update_survives_reload(self):
        a, b = self.root / "a.json", self.root / "b.json"
        write_json(a, {"同一题": "A"})
        write_json(b, {"同一题": "B"})
        bank = LocalBank([a, b])
        self.assertEqual(bank.load(), 1)
        self.assertEqual(bank.lookup("同一题"), "B")
        bank.add("同一题", "C")
        target = self.root / "out.json"
        bank.save(target)
        self.assertEqual(json.loads(target.read_text(encoding="utf8")), {"同一题": "C"})

    def test_corrupt_files_are_read_only(self):
        for name, raw in [("a.json", b'{"x":"A\xff"}'), ("b.json", b"  "), ("a.jsonl", b'{"x":"A"}\n{"y"')]:
            with self.subTest(name=name):
                path = self.root / name
                path.write_bytes(raw)
                bank = LocalBank(path)
                bank.load()
                if name.endswith("jsonl"):
                    self.assertEqual(bank.lookup("x"), "A")
                self.assertIsNone(bank.save())
                self.assertEqual(path.read_bytes(), raw)

    def test_replace_failure_leaves_no_temporary_files(self):
        path = self.root / "bank.json"
        write_json(path, {"x": "A"})
        with patch("api.storage.os.replace", side_effect=OSError), self.assertRaises(OSError):
            write_json(path, {"x": "B"})
        self.assertEqual(list(self.root.iterdir()), [path])
        self.assertEqual(json.loads(path.read_text()), {"x": "A"})

    def test_providers_keep_distinct_caches(self):
        from api.answer import Tiku

        first, second = Tiku(), Tiku()
        for provider, filename in ((first, "one.json"), (second, "two.json")):
            provider.config_set({"cache_file": str(self.root / filename)})
            provider.init_tiku()
        first.cache_dao().add_cache("问题", "A")
        second.cache_dao().add_cache("问题", "B")
        self.assertEqual(first.cache_dao().get_cache("问题"), "A")
        self.assertEqual(second.cache_dao().get_cache("问题"), "B")

    def test_corrupt_cache_never_replaced(self):
        from api.answer import CacheDAO

        path = self.root / "cache.json"
        for raw in [b"[]", b'{"a":', b'{"a":"\xff"}']:
            path.write_bytes(raw)
            cache = CacheDAO(path)
            self.assertIsNone(cache.get_cache("test"))
            cache.add_cache("test", "A")
            self.assertEqual(path.read_bytes(), raw)
