"""附件范围、同格断行及字段比较的回归用例。"""
import copy
import unittest
from compare_attachments import compare


class AttachmentRules(unittest.TestCase):
    def fixture(self):
        item = {"key": "材料表", "title": "附件二：材料表", "position": 183,
                "identity_evidence": "材料来源角色及正文表名已核实",
                "tables": [{"key": "表1", "location": "表1", "complete": True,
                            "fields": [{"parts": ["交货", "方式"], "location": "表1行1列7"}],
                            "data_rows": []}]}
        side = {"scope": {"source": "原件", "start": 180, "end": 198, "complete": True},
                "attachments": [item]}
        return {"template": copy.deepcopy(side), "contract": copy.deepcopy(side)}

    def test_wrapped_cell_and_filled_values(self):
        payload = self.fixture()
        table = payload["contract"]["attachments"][0]["tables"][0]
        table["fields"][0]["parts"] = ["交货方式"]
        table["data_rows"] = [["数值与填写人均发生变化"]]
        result = compare(payload)
        self.assertEqual(result["matched"][0]["tables"][0]["status"], "unchanged")

    def test_field_name_change_and_duplicate_count(self):
        payload = self.fixture()
        table = payload["contract"]["attachments"][0]["tables"][0]
        table["fields"][0]["parts"] = ["交付方式"]
        table["fields"].append(copy.deepcopy(table["fields"][0]))
        result = compare(payload)["matched"][0]["tables"][0]
        self.assertEqual(result["removed_fields"][0]["name"], "交货方式")
        self.assertEqual(result["added_fields"][0]["count"], 2)

    def test_outside_template_cannot_mask_added_attachment(self):
        payload = self.fixture()
        payload["template"]["attachments"][0]["position"] = 50
        result = compare(payload)
        self.assertEqual(result["counts"]["template"], 0)
        self.assertEqual(result["added"][0]["key"], "材料表")
        self.assertEqual(len(result["out_of_scope"]["template"]), 1)

    def test_extra_and_missing_names_even_when_counts_equal(self):
        payload = self.fixture()
        payload["contract"]["attachments"][0]["key"] = "安全协议"
        payload["contract"]["attachments"][0]["title"] = "附件三：安全协议"
        result = compare(payload)
        self.assertEqual(result["counts"]["delta"], 0)
        self.assertEqual(result["added"][0]["title"], "附件三：安全协议")
        self.assertEqual(result["missing"][0]["title"], "附件二：材料表")

    def test_number_change_retains_identity(self):
        payload = self.fixture()
        payload["contract"]["attachments"][0]["title"] = "附件一：材料表"
        result = compare(payload)
        self.assertFalse(result["added"])
        self.assertFalse(result["missing"])
        self.assertFalse(result["matched"][0]["title_changed"])

    def test_incomplete_scope_retains_missing_as_pending(self):
        payload = self.fixture()
        payload["contract"]["attachments"] = []
        payload["contract"]["scope"]["complete"] = False
        result = compare(payload)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["missing"])
        self.assertEqual(result["pending"][0]["proposed"], "missing")

    def test_incomplete_fields_cannot_pass_as_equal(self):
        payload = self.fixture()
        payload["contract"]["attachments"][0]["tables"][0]["complete"] = False
        result = compare(payload)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["matched"][0]["tables"])

    def test_missing_field_evidence_cannot_pass_as_equal(self):
        payload = self.fixture()
        payload["template"]["attachments"][0]["tables"][0]["fields"] = []
        payload["contract"]["attachments"][0]["tables"][0]["fields"] = []
        result = compare(payload)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["matched"][0]["tables"])

    def test_duplicate_role_is_rejected(self):
        payload = self.fixture()
        payload["template"]["attachments"] *= 2
        with self.assertRaises(ValueError):
            compare(payload)


if __name__ == "__main__":
    unittest.main()
