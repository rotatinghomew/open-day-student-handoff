import json
import unittest
from datetime import datetime
from pathlib import Path


class SourceRecordsTest(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "data" / "source_records.json"
        self.data = json.loads(path.read_text(encoding="utf-8"))

    def instant(self, value):
        instant = datetime.fromisoformat(value)
        self.assertIsNotNone(instant.utcoffset())
        return instant

    def test_source_documents_agree(self):
        early, late = self.data["observations"][-2:]
        cut = self.instant(self.data["closures"][0]["at"])
        self.assertLess(self.instant(early["at"]), cut)
        self.assertLess(cut, self.instant(late["at"]))
        self.assertEqual(early["handover"], late["handover"])
        self.assertLess(self.instant(late["at"]), self.instant(late["reported_at"]))
        self.assertNotIn("annex", self.data["children"][2]["stations"])

