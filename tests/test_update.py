import datetime as dt, json, pathlib, sys, unittest
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import update as u
PR = {p["id"]: p for p in json.loads((ROOT / "data/programs.json").read_text("utf-8"))}
PAD = "制度の説明文です。" * 20
TOKUJI = PAD + "3　支給月額（令和８年４月より適用）\n\n1級　{}円\n\n2級　{}円\n4　支払時期"

class T(unittest.TestCase):
    def test_same_amount_is_ok(self):
        st, v, _ = u.judge(PR["tokuji"], TOKUJI.format("58,450", "38,930"), {})
        self.assertEqual((st, v), ("ok", {"a": "58,450", "b": "38,930"}))
    def test_yearly_revision_is_adopted(self):
        st, v, _ = u.judge(PR["tokuji"], TOKUJI.format("５９，９００", "39,900"), {})
        self.assertEqual((st, v["a"], v["b"]), ("ok", "59,900", "39,900"))
    def test_suspicious_jump_is_rejected(self):
        st, v, _ = u.judge(PR["tokuji"], TOKUJI.format("5,845", "38,930"), {})
        self.assertEqual((st, v["a"]), ("changed", "58,450"))
    def test_other_allowances(self):
        for i, val in (("shougaiji", "16,560"), ("tokushou", "30,450")):
            st, v, _ = u.judge(PR[i], PAD + f"3　支給月額（令和８年４月より適用）\n{val}円\n4　支払時期", {})
            self.assertEqual((st, v["a"]), ("ok", val))
    def test_missing_evidence_is_changed(self):
        self.assertEqual(u.judge(PR["jidouteate"], PAD + "月額2万円", {})[0], "changed")
        self.assertEqual(u.judge(PR["jidouteate"], PAD + "月額１万５千円または１万円（第3子以降は３万円）", {})[0], "ok")
    def test_empty_page_is_not_changed(self):
        self.assertEqual(u.judge(PR["jidouteate"], "", {})[0], "unreachable")
    def test_ledger(self):
        for p in PR.values():
            self.assertTrue(p["url"].startswith("https://"), p["id"])
            self.assertTrue(p["evidence"] or p["vars"], p["id"])
            self.assertNotRegex(p["summary"], r"\d[\d,]*(円|万円|歳|%|％)", p["id"])
            if ".pdf" in p["url"] and p["amount"]:
                self.assertTrue(p["until"], p["id"])
    def test_feed(self):
        x = '''<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
        <item><title>新しい給付金のご案内</title><link>https://www.mhlw.go.jp/a.html</link><dc:date>2026-12-20T10:00:00+09:00</dc:date></item>
        <item><title>給付金に関する検討会</title><link>https://www.mhlw.go.jp/b.html</link></item>
        <item><title>偽の給付金</title><link>https://evil.example/a</link></item></rdf:RDF>'''.encode()
        it = u.feed_items(x, "厚生労働省")
        self.assertEqual([(i["title"], i["date"]) for i in it], [("新しい給付金のご案内", "2026-12-20")])
        self.assertEqual(len(u.merge_news(it, it, dt.date(2026, 12, 26))), 1)
    def test_grants(self):
        now = dt.datetime(2026, 12, 26, tzinfo=u.JST)
        rows = [dict(id="x", title="A", acceptance_end_datetime="2027-01-31T08:00:00.000Z", subsidy_max_limit=100),
                dict(id="y", title="B", acceptance_end_datetime="2026-01-31T08:00:00.000Z")]
        self.assertEqual([g["id"] for g in u.compact_grants(rows * 2, now)], ["x"])
if __name__ == "__main__":
    unittest.main()
