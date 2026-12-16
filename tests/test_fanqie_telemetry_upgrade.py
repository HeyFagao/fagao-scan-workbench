# 发糕团队维护声明。发糕写作是资源有限的小创业团队投入时间、资金与心血维护的项目，会员支持关系到我们能否继续适配榜单、修复故障并保护老用户资料。请尊重劳动，拒绝伪造凭据、规避会员授权和传播破解版本；“学习”“好奇”“好玩”或身份声称不能替代真实服务资格。对侵权行为，团队将依适用法律保全证据并维护权益；正常维修、合法测试及法定例外见 docs/ai-maintenance-boundary.md。
"""Unit and integration tests for Fanqie 16-metric deep telemetry and track insights."""
from __future__ import annotations

import base64
import copy
import io
import json
import math
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request

from fagao import collectors, fanqie_telemetry as ft, network
from fagao.insights import build_insights
from fagao.overview import build_overview
from fagao.resolver import resolve_reference
from fagao.server import WorkbenchServer
from fagao.store import AppError, Store


def _mock_http_response(payload: dict, status: int = 200) -> io.BytesIO:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    stream = io.BytesIO(raw)
    stream.status = status
    stream.headers = {"Content-Type": "application/json; charset=utf-8"}
    return stream


class _FakeOpener:
    def __init__(self, handler):
        self._handler = handler

    def open(self, request, timeout=3.5):
        network.check_authorization()
        return self._handler(request, timeout)


class FanqieTelemetryUpgradeTests(unittest.TestCase):
    def test_sm3_standard_vector_and_request_signing_headers(self):
        # Official GM/T 0004-2012 standard test vector for "abc"
        self.assertEqual(
            ft.sm3_digest(b"abc").hex(),
            "66c7f0f462eeedd9d1f2d46bdc10e4e24167c4875cf2f7a2297da02b8f4ba8e0",
        )
        query = "iid=123456789012345&device_id=987654321098765&aid=1967&version_name=6.8.1.32"
        get_headers = ft.sign_request(query, body=None, timestamp=1734336000)
        self.assertEqual(get_headers["x-khronos"], "1734336000")
        self.assertNotIn("X-SS-STUB", get_headers)
        self.assertGreater(len(base64.b64decode(get_headers["x-argus"])), 32)
        self.assertGreater(len(base64.b64decode(get_headers["x-ladon"])), 16)

        body = b'{"group_id":"7123456789"}'
        post_headers = ft.sign_request(query, body=body, timestamp=1734336000)
        self.assertIn("X-SS-STUB", post_headers)
        self.assertEqual(len(post_headers["X-SS-STUB"]), 32)

    def test_sixteen_deep_metrics_derived_scores_and_idempotency(self):
        # 1) S-grade newcomer dark horse
        raw_dark_horse = {
            "score": "9.3",
            "urge_update": "2140",
            "read_count_all": "580000",
            "shelf_cnt_history": "142000",
            "reader_uv_14day": "96000",
            "read_dcnt_30d": "132000",
            "add_shelf_count_14d": "25200",
            "score_cnt": "3680",
            "listen_uv_14day": "26800",
            "listen_uv_30day": "41000",
            "author_level": "Lv.2作家",
            "book_count": "1",
            "major_coldstart": "11",
            "risk_rate": "2",
            "cold_start_audit_status": "3",
            "fanqie_ip_adaptation": "1",
            "serial_count": "108",
            "word_number": "240000",
        }
        tel = ft.compute_book_telemetry(raw_dark_horse)
        self.assertEqual(tel["score"], 9.3)
        self.assertEqual(tel["urge_count"], 2140)
        self.assertEqual(tel["click_count"], 580000)
        self.assertEqual(tel["shelf_count"], 142000)
        self.assertEqual(tel["read_count_14d"], 96000)
        self.assertEqual(tel["read_count_30d"], 132000)
        self.assertEqual(tel["shelf_count_14d"], 25200)
        self.assertEqual(tel["comment_count"], 3680)
        self.assertEqual(tel["listen_count_14d"], 26800)
        self.assertEqual(tel["listen_count_30d"], 41000)
        self.assertEqual(tel["author_level"], "Lv.2")
        self.assertEqual(tel["author_book_count"], 1)
        self.assertEqual(tel["cold_start_group"], "当前主流")
        self.assertEqual(tel["cold_start_group_code"], "11")
        self.assertEqual(tel["risk_level"], "常态")
        self.assertEqual(tel["cold_start_audit"], "已通过/已放量")
        self.assertTrue(tel["ip_adaptation"])
        self.assertGreaterEqual(tel["dhrs_score"], 80.0)
        self.assertTrue(tel["is_dark_horse"])
        self.assertTrue(tel["is_newcomer"])
        self.assertTrue(tel["is_mainstream_pool"])
        self.assertTrue(tel["is_high_audio"])
        self.assertAlmostEqual(tel["read_to_shelf_rate"], round(25200 / 96000, 4))
        self.assertAlmostEqual(tel["listen_ratio"], round(26800 / 96000, 4))
        self.assertEqual(tel["archetype"], "S")

        # Strict idempotency across persistence roundtrip
        self.assertEqual(ft.compute_book_telemetry(tel), tel)

        # 2) W-grade hall-of-fame / legacy pool book is never misclassified as newcomer dark horse
        raw_legacy = {
            "read_count_all": 9500000,
            "shelf_cnt_history": 1100000,
            "reader_uv_14day": 210000,
            "read_dcnt_30d": 520000,
            "add_shelf_count_14d": 18000,
            "author_level": "殿堂作家",
            "book_count": 9,
            "major_coldstart": "10",
            "risk_rate": "2",
            "cold_start_audit_status": "3",
            "serial_count": 1200,
        }
        legacy_tel = ft.compute_book_telemetry(raw_legacy)
        self.assertEqual(legacy_tel["author_level"], "殿堂")
        self.assertEqual(legacy_tel["cold_start_group"], "存量老书")
        self.assertFalse(legacy_tel["is_dark_horse"])
        self.assertFalse(legacy_tel["is_newcomer"])
        self.assertFalse(legacy_tel["is_mainstream_pool"])
        self.assertEqual(legacy_tel["archetype"], "W")

        # 3) R-grade hidden demotion / risk throttle
        raw_risk = {
            "read_count_all": 200000,
            "shelf_cnt_history": 30000,
            "reader_uv_14day": 15000,
            "author_level": "Lv.2",
            "book_count": 2,
            "major_coldstart": "11",
            "risk_rate": "2",
            "quality_rate": "30",
            "op_tag": "1735,535",
        }
        risk_tel = ft.compute_book_telemetry(raw_risk)
        self.assertIn("降权观察", risk_tel["risk_level"])
        self.assertEqual(risk_tel["archetype"], "R")
        self.assertFalse(risk_tel["is_dark_horse"])

        # 4) Missing / zero / malformed inputs never produce NaN or Infinity
        degraded_tel = ft.compute_book_telemetry(
            {"score": "0", "read_count_all": "0", "reader_uv_14day": "--", "author_level": "未知"}
        )
        self.assertIsNone(degraded_tel["score"])
        self.assertIsNone(degraded_tel["read_to_shelf_rate"])
        self.assertIsNone(degraded_tel["listen_ratio"])
        self.assertIsNone(degraded_tel["author_level"])
        for value in degraded_tel.values():
            if isinstance(value, float):
                self.assertTrue(math.isfinite(value))

    def test_batch_enrichment_ttl_cache_graceful_fallback_and_membership_guard(self):
        calls = []

        def handle_http(request, timeout):
            url = request.full_url
            calls.append(url)
            parsed = urllib.parse.urlsplit(url)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == ft.PATH_MULTI_DETAIL:
                bids = qs["book_id"][0].split(",")
                return _mock_http_response({
                    "code": 0,
                    "data": [
                        {
                            "book_id": bids[0],
                            "score": "9.1",
                            "read_count_all": 420000,
                            "shelf_cnt_history": 98000,
                            "reader_uv_14day": 74000,
                            "read_dcnt_30d": 110000,
                            "add_shelf_count_14d": 18500,
                            "listen_uv_14day": 19200,
                            "listen_uv_30day": 31000,
                            "major_coldstart": "11",
                            "risk_rate": "2",
                            "cold_start_audit_status": "3",
                            "fanqie_ip_adaptation": "0",
                            "author_id": "auth_1001",
                            "last_chapter_item_id": "chap_901",
                            "serial_count": 96,
                        },
                        {
                            "book_id": bids[1],
                            "score": "8.8",
                            "read_count_all": 380000,
                            "shelf_cnt_history": 81000,
                            "reader_uv_14day": 61000,
                            "read_dcnt_30d": 95000,
                            "add_shelf_count_14d": 13400,
                            "listen_uv_14day": 11000,
                            "listen_uv_30day": 18000,
                            "major_coldstart": "11",
                            "risk_rate": "2",
                            "cold_start_audit_status": "3",
                            "author_id": "auth_1001",  # Same author -> deduplicated!
                            "last_chapter_item_id": "chap_902",
                            "serial_count": 110,
                        },
                    ],
                })
            if parsed.path == ft.PATH_AUTHOR_BASIC:
                return _mock_http_response({"code": 0, "data": {"user_title_infos": [{"title_text": "Lv.3作家"}]}})
            if parsed.path == ft.PATH_AUTHOR_BOOKS:
                return _mock_http_response({"code": 0, "data": {"total": 2}})
            if parsed.path.startswith(ft.PATH_COMMENT_PREFIX):
                return _mock_http_response({"code": 0, "data": {"extra": {"score_cnt": 1520}}})
            if parsed.path == ft.PATH_URGE_UPDATE:
                if qs.get("item_id") == ["chap_902"]:
                    raise TimeoutError("simulated urge sub-call timeout")
                return _mock_http_response({"code": 0, "data": {"total_cnt": 960}})
            raise AssertionError(f"Unexpected telemetry URL: {url}")

        with tempfile.TemporaryDirectory() as tmp:
            books = [
                {"id": "7100001", "title": "作品一", "rank": 1, "metrics": [{"name": "字数", "value": 210000, "unit": "字"}]},
                {"id": "7100002", "title": "作品二", "rank": 2, "metrics": [{"name": "字数", "value": 240000, "unit": "字"}]},
            ]
            with patch.object(ft.network, "build_opener", return_value=_FakeOpener(handle_http)):
                ft.enrich_fanqie_books(books, data_dir=tmp)

            # Same author_id "auth_1001" must only be queried once across both books
            author_basic_calls = [u for u in calls if ft.PATH_AUTHOR_BASIC in u]
            self.assertEqual(len(author_basic_calls), 1)
            self.assertEqual(books[0]["telemetry"]["author_level"], "Lv.3")
            self.assertEqual(books[0]["telemetry"]["author_book_count"], 2)
            self.assertEqual(books[0]["telemetry"]["comment_count"], 1520)
            self.assertEqual(books[0]["telemetry"]["urge_count"], 960)
            # Second book timed out on urge sub-call -> graceful None fallback, other metrics intact
            self.assertIsNone(books[1]["telemetry"]["urge_count"])
            self.assertEqual(books[1]["telemetry"]["read_count_14d"], 61000)

            # Second run hits fresh bounded TTL disk cache with ZERO upstream HTTP calls
            calls.clear()
            cached_books = [
                {"id": "7100001", "title": "作品一", "rank": 1},
            ]
            with patch.object(ft.network, "build_opener", return_value=_FakeOpener(handle_http)):
                ft.enrich_fanqie_books(cached_books, data_dir=tmp)
            self.assertEqual(calls, [])
            self.assertEqual(cached_books[0]["telemetry"]["read_count_14d"], 74000)

            # Membership expiry inside authorized_requests must propagate immediately and never be swallowed
            def deny():
                raise AppError("membership_expired", "会员已到期", 403)

            with network.authorized_requests(deny), self.assertRaises(AppError) as caught:
                ft.enrich_fanqie_books([{"id": "7999999", "title": "未缓存书", "rank": 1}], data_dir=tmp)
            self.assertEqual(caught.exception.code, "membership_expired")

    def test_track_insights_traffic_lights_and_recommendations(self):
        # Green light board: mainstream pool + newcomer breakout
        green_books = []
        for idx in range(1, 7):
            is_new = idx <= 4
            tel = ft.compute_book_telemetry({
                "score": 9.0,
                "urge_update": 1200 + idx * 100,
                "read_count_all": 450000,
                "shelf_cnt_history": 115000,
                "reader_uv_14day": 70000 + idx * 5000,
                "read_dcnt_30d": 105000 + idx * 5000,
                "add_shelf_count_14d": 18000 + idx * 1000,
                "score_cnt": 2100,
                "listen_uv_14day": 23000 + idx * 1000,
                "listen_uv_30day": 36000,
                "author_level": "Lv.2" if is_new else "Lv.5",
                "book_count": 1 if is_new else 6,
                "major_coldstart": "11",
                "risk_rate": "2",
                "cold_start_audit_status": "3",
                "serial_count": 105,
                "word_number": 230000,
            })
            green_books.append({"id": f"720000{idx}", "title": f"新锐作品{idx}", "author": f"作者{idx}", "rank": idx, "telemetry": tel})

        green_snap = {"platform": "fanqie", "channel": "男频", "category": "都市脑洞", "board": "新书榜", "books": green_books}
        orig_copy = copy.deepcopy(green_snap)
        ins = ft.build_fanqie_insights(green_snap)
        self.assertEqual(green_snap, orig_copy)
        self.assertTrue(ins["available"])
        self.assertEqual(ins["traffic_light"]["level"], "green")
        self.assertAlmostEqual(ins["newcomer_breakout_rate"], round(4 / 6, 4))
        self.assertGreaterEqual(ins["dark_horse_count"], 4)
        self.assertGreaterEqual(len(ins["top_dark_horses"]), 3)
        self.assertEqual(ins["cold_start_distribution"][0]["code"], "11")
        self.assertTrue(2 <= len(ins["recommendations"]) <= 4)
        self.assertEqual(ins["quick_filter_counts"]["all"], 6)
        self.assertEqual(ins["quick_filter_counts"]["newcomer"], 4)
        self.assertEqual(ins["quick_filter_counts"]["mainstream_pool"], 6)

        # Red light board: legacy pool & hall-of-fame monopoly
        red_books = []
        for idx in range(1, 7):
            tel = ft.compute_book_telemetry({
                "read_count_all": 8000000,
                "shelf_cnt_history": 900000,
                "reader_uv_14day": 150000,
                "read_dcnt_30d": 420000,
                "add_shelf_count_14d": 12000,
                "listen_uv_14day": 15000,
                "author_level": "殿堂",
                "book_count": 10,
                "major_coldstart": "10",
                "risk_rate": "2",
                "cold_start_audit_status": "3",
                "serial_count": 1100,
            })
            red_books.append({"id": f"730000{idx}", "title": f"老书作品{idx}", "author": f"大神{idx}", "rank": idx, "telemetry": tel})
        red_ins = ft.build_fanqie_insights({"platform": "fanqie", "category": "传统玄幻", "books": red_books})
        self.assertEqual(red_ins["traffic_light"]["level"], "red")
        self.assertEqual(red_ins["newcomer_breakout_rate"], 0.0)

        # Non-Fanqie platforms return None cleanly
        for other_platform in ("qidian", "jjwxc", "zhihu_story", "goodnovel", "hongguo_official"):
            self.assertIsNone(ft.build_fanqie_insights({"platform": other_platform, "books": red_books}))

    def test_store_server_insights_overview_and_original_rank_preservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            t_low_rank_dark_horse = ft.compute_book_telemetry({
                "score": 9.4,
                "urge_update": 3200,
                "read_count_all": 500000,
                "shelf_cnt_history": 135000,
                "reader_uv_14day": 112000,
                "read_dcnt_30d": 145000,
                "add_shelf_count_14d": 31000,
                "score_cnt": 4100,
                "listen_uv_14day": 34000,
                "listen_uv_30day": 48000,
                "author_level": "Lv.1",
                "book_count": 1,
                "major_coldstart": "11",
                "risk_rate": "2",
                "cold_start_audit_status": "3",
                "fanqie_ip_adaptation": "1",
                "serial_count": 95,
                "word_number": 210000,
            })
            t_front_veteran = ft.compute_book_telemetry({
                "score": 8.7,
                "urge_update": 410,
                "read_count_all": 6000000,
                "shelf_cnt_history": 700000,
                "reader_uv_14day": 58000,
                "read_dcnt_30d": 190000,
                "add_shelf_count_14d": 6200,
                "score_cnt": 9200,
                "listen_uv_14day": 8000,
                "listen_uv_30day": 21000,
                "author_level": "殿堂",
                "book_count": 11,
                "major_coldstart": "10",
                "risk_rate": "2",
                "cold_start_audit_status": "3",
                "serial_count": 980,
                "word_number": 2400000,
            })
            saved = store.save_snapshot({
                "platform": "fanqie",
                "channel": "女频",
                "category": "古言脑洞",
                "board": "新书榜",
                "data_date": "2026-12-16",
                "categories": ["古言脑洞"],
                "complete": True,
                "books": [
                    {
                        "id": "7400001",
                        "title": "前排老书样本",
                        "author": "老作者",
                        "rank": 2,
                        "metrics": [{"name": "在读", "value": 58000, "unit": "人"}, {"name": "字数", "value": 2400000, "unit": "字"}],
                        "telemetry": t_front_veteran,
                    },
                    {
                        "id": "7400014",
                        "title": "第十四名黑马新书",
                        "author": "新人作者",
                        "rank": 14,
                        "metrics": [{"name": "在读", "value": 112000, "unit": "人"}, {"name": "字数", "value": 210000, "unit": "字"}],
                        "telemetry": t_low_rank_dark_horse,
                    },
                ],
            })
            self.assertIn("fanqie_insights", saved)
            self.assertTrue(saved["fanqie_insights"]["available"])
            # Metadata polling must remain lean and omit fanqie_insights / books
            state_meta = store.state()["snapshots"][0]
            self.assertNotIn("fanqie_insights", state_meta)
            self.assertNotIn("books", state_meta)

            # Sort by dhrs_score / read_14d / urge_count and filter by dark_horse while preserving original rank 14!
            store.set_view({
                "mode": "long",
                "platform": "fanqie",
                "snapshot_id": saved["id"],
                "filters": {"sort": "dhrs_score", "fanqie_filter": "dark_horse"},
            })
            view = store.state()["views"]["long"]
            self.assertEqual(view["ordered_ids"], ["7400014"])
            loaded = store.snapshot(saved["id"])
            book_14 = next(b for b in loaded["books"] if b["id"] == "7400014")
            self.assertEqual(book_14["rank"], 14)

            # WorkBuddy reference resolution: ordinal "第一本" finds filtered #1 (7400014), while "第2名" still finds original rank 2 (7400001)!
            self.assertEqual(resolve_reference("分析第一本", store.context())["book_id"], "7400014")
            self.assertEqual(resolve_reference("分析番茄新书榜第2名", store.context())["book_id"], "7400001")

            # Legacy Fanqie snapshot (without saved telemetry) stays immutable in Store.snapshot(),
            # while GET /api/snapshots/<id>, build_insights, and build_overview all expose fanqie_insights cleanly!
            legacy = store.save_snapshot({
                "platform": "fanqie",
                "channel": "男频",
                "category": "玄幻脑洞",
                "board": "新书榜",
                "books": [{"id": "7500001", "title": "旧版书目", "rank": 1}],
            })
            self.assertNotIn("fanqie_insights", store.snapshot(legacy["id"]))

            ins_report = build_insights(saved)
            self.assertTrue(ins_report["fanqie_insights"]["available"])
            overview_report = build_overview([saved])
            fq_panel = next(p for p in overview_report["platforms"] if p["platform"] == "fanqie")
            self.assertTrue(fq_panel["fanqie_insights"]["available"])
            qd_panel = next(p for p in overview_report["platforms"] if p["platform"] == "qidian")
            self.assertIsNone(qd_panel["fanqie_insights"])

            # Verify HTTP GET /api/snapshots/<id> attaches fanqie_insights even for legacy snapshots
            server = WorkbenchServer(("127.0.0.1", 0), store=store)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/api/snapshots/{legacy['id']}"
                req = urllib.request.Request(url, headers={"Host": f"127.0.0.1:{server.server_port}"})
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(req, timeout=3) as resp:
                    http_snap = json.loads(resp.read().decode("utf-8"))
                self.assertIn("fanqie_insights", http_snap)
                self.assertFalse(http_snap["fanqie_insights"]["available"])
                # Store record itself remained untouched
                self.assertNotIn("fanqie_insights", store.snapshot(legacy["id"]))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_collector_opt_in_telemetry_enriches_books_and_degrades_cleanly_on_network_failure(self):
        row = {
            "bookId": "7600001",
            "currentPos": 5,
            "bookName": "直采测试书",
            "author": "测试作者",
            "abstract": "测试简介",
            "read_count": "65000",
            "wordNumber": "180000",
            "creationStatus": "1",
        }
        rank_html = (
            '<a href="/rank/0_1_253">古言脑洞</a><script>__INITIAL_STATE__='
            + json.dumps({"rank": {"book_list": [row], "rankVersion": "1734336000"}})
            + "</script>"
        )
        empty_page = json.dumps({"code": 0, "data": {"book_list": []}})

        with patch("fagao.collectors._fetch", side_effect=[rank_html, empty_page]), \
             patch("fagao.collectors.time.sleep"), \
             patch("fagao.fanqie_telemetry.fetch_fanqie_telemetry_map", return_value={
                 "7600001": {
                     "tier": "L3_FULL",
                     "raw": {
                         "book_id": "7600001",
                         "score": "9.0",
                         "urge_update": 880,
                         "read_count_all": 310000,
                         "shelf_cnt_history": 72000,
                         "reader_uv_14day": 65000,
                         "read_dcnt_30d": 92000,
                         "add_shelf_count_14d": 15600,
                         "score_cnt": 1300,
                         "listen_uv_14day": 16000,
                         "listen_uv_30day": 25000,
                         "author_level": "Lv.2",
                         "book_count": 1,
                         "major_coldstart": "11",
                         "risk_rate": "2",
                         "cold_start_audit_status": "3",
                         "fanqie_ip_adaptation": "1",
                     },
                 }
             }):
            result = collectors._fanqie({"limit": 1, "telemetry": True}, None)

        self.assertEqual(result["books"][0]["rank"], 5)
        self.assertEqual(result["books"][0]["telemetry"]["urge_count"], 880)
        self.assertEqual(result["books"][0]["telemetry"]["cold_start_group"], "当前主流")
        self.assertTrue(result["fanqie_insights"]["available"])

        # Even if upstream telemetry throws a network error, ranking collection still succeeds
        with patch("fagao.collectors._fetch", side_effect=[rank_html, empty_page]), \
             patch("fagao.collectors.time.sleep"), \
             patch("fagao.fanqie_telemetry.fetch_fanqie_telemetry_map", side_effect=urllib.error.URLError("timeout")):
            degraded = collectors._fanqie({"limit": 1, "telemetry": True}, None)
        self.assertEqual(len(degraded["books"]), 1)
        self.assertEqual(degraded["books"][0]["title"], "直采测试书")
        self.assertIn("fanqie_insights", degraded)


if __name__ == "__main__":
    unittest.main()
