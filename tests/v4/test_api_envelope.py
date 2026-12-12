"""API v4 canonical request/success/failure 信封、11 码错误与版本化目录契约。

Req: F313——先红后绿；三模块公开形钉死于此，v3 contracts 不在本单面。
"""
import hashlib
import json
import unittest

from agorad.api import (
    ERROR_HTTP,
    ActionSpec,
    ApiCatalog,
    ApiError,
    Request,
    failure,
    parse_request,
    success,
)


def _err(code, message="boom", details=None):
    return ApiError(code=code, message=message, details=details or {})


class TestRequest(unittest.TestCase):
    def test_request_frozen_with_defaults(self):  # Req: F313
        r = Request(request_id="r1", params={"a": 1})
        self.assertEqual(
            (r.request_id, r.params, r.operation_id), ("r1", {"a": 1}, None))
        self.assertTrue(Request.__dataclass_params__.frozen)
        with self.assertRaises(AttributeError):
            r.request_id = "r2"  # frozen 不可变

    def test_parse_request_read_may_omit_operation_id(self):  # Req: F313
        r = parse_request({"request_id": "r1", "params": {"x": 2}},
                          mutation=False)
        self.assertEqual(r, Request(request_id="r1", params={"x": 2}))
        r2 = parse_request({"request_id": "r1", "operation_id": "op1",
                            "params": {}}, mutation=False)
        self.assertEqual(r2.operation_id, "op1")

    def test_parse_request_mutation_requires_operation_id(self):  # Req: F313
        with self.assertRaises(ApiError) as cm:
            parse_request({"request_id": "r1", "params": {}}, mutation=True)
        self.assertEqual(cm.exception.code, "invalid_argument")

    def test_parse_request_rejects_bad_shapes(self):  # Req: F313
        cases = [
            {"operation_id": "o", "params": {}},  # 缺 request_id
            {"request_id": 7, "params": {}},  # id 非字符串
            {"request_id": True, "params": {}},  # bool 冒充字符串
            {"request_id": "r"},  # 缺 params
            {"request_id": "r", "params": []},  # params 非 dict
            {"request_id": "r", "params": {}, "extra": 1},  # 未知顶层键
            {1: "a", "extra": 2},  # 非字符串键混入：仍 invalid_argument 非 TypeError
            {"request_id": "r", "operation_id": 9, "params": {}},
        ]
        for raw in cases:
            with self.assertRaises(ApiError) as cm:
                parse_request(raw, mutation=False)
            self.assertEqual(cm.exception.code, "invalid_argument", raw)
        with self.assertRaises(ApiError):
            parse_request(["not", "a", "dict"], mutation=False)


class TestApiError(unittest.TestCase):
    def test_api_error_is_exception_with_details(self):  # Req: F313
        e = _err("not_found", "no such task", {"task_id": "t"})
        self.assertIsInstance(e, Exception)
        self.assertEqual((e.code, e.message, e.details),
                         ("not_found", "no such task", {"task_id": "t"}))
        self.assertEqual(e.http_status, 404)
        self.assertEqual(str(e), "no such task")

    def test_api_error_frozen_http_status_read_only(self):  # Req: F313
        e = _err("conflict")
        with self.assertRaises(AttributeError):
            e.code = "internal"
        with self.assertRaises(AttributeError):
            e.http_status = 500  # 只读属性，来自 ERROR_HTTP 投影

    def test_api_error_rejects_unknown_code(self):  # Req: F313
        with self.assertRaises(ValueError):
            _err("bogus")  # 构造期 fail-fast，错误路径不许 KeyError

    def test_no_f311_forbidden_names(self):  # Req: F313
        import agorad.api.errors as errors
        for name in ("error_code_for_http", "error_code_for_mcp", "revoke"):
            self.assertFalse(hasattr(errors, name), name)
            self.assertFalse(hasattr(ApiError, name), name)


class TestErrorHttp(unittest.TestCase):
    def test_error_http_mapping_pinned_11_codes(self):  # Req: F313
        self.assertEqual(ERROR_HTTP, {
            "invalid_argument": 400, "unauthenticated": 401,
            "unauthorized": 403, "not_found": 404, "timeout": 408,
            "conflict": 409, "version_conflict": 409,
            "idempotency_conflict": 409, "state_conflict": 409,
            "unavailable": 503, "internal": 500})
        self.assertEqual(len(ERROR_HTTP), 11)

    def test_http_status_per_code(self):  # Req: F313
        for code, status in ERROR_HTTP.items():
            self.assertEqual(_err(code).http_status, status)
        self.assertEqual(_err("timeout").http_status, 408)  # 预算内未完成


class TestActionSpec(unittest.TestCase):
    def test_action_spec_defaults_and_frozen(self):  # Req: F313
        s = ActionSpec(resource="task", action="cancel",
                       entry="task_cancel", mutation=True)
        self.assertEqual((s.telemetry, s.roles, s.scope, s.versioned,
                          s.errors), (False, (), "global", False, ()))
        self.assertEqual((s.request_schema, s.response_schema), ({}, {}))
        self.assertTrue(ActionSpec.__dataclass_params__.frozen)

    def test_action_spec_dict_defaults_not_shared(self):  # Req: F313
        a = ActionSpec(resource="r", action="a", entry="e", mutation=False)
        b = ActionSpec(resource="r2", action="a2", entry="e2", mutation=True)
        a.request_schema["k"] = 1
        a.response_schema["j"] = 2
        self.assertEqual(b.request_schema, {})
        self.assertEqual(b.response_schema, {})


class TestCatalog(unittest.TestCase):
    def _spec(self, resource, action):
        return ActionSpec(resource=resource, action=action,
                          entry=f"{resource}_{action}", mutation=False)

    def test_duplicate_registration_rejected(self):  # Req: F313
        c = ApiCatalog()
        c.register(self._spec("task", "cancel"))
        with self.assertRaises(ApiError) as cm:
            c.register(self._spec("task", "cancel"))
        self.assertEqual(cm.exception.code, "conflict")

    def test_catalog_document_shape_sorted(self):  # Req: F313
        c = ApiCatalog()
        c.register(self._spec("timer", "create"))
        c.register(self._spec("task", "cancel"))
        c.register(self._spec("task", "create"))
        doc = c.catalog_document()
        self.assertEqual(doc["api_version"], 4)
        self.assertEqual([(a["resource"], a["action"]) for a in
                          doc["actions"]],
                         [("task", "cancel"), ("task", "create"),
                          ("timer", "create")])
        expect = hashlib.sha256(json.dumps(
            doc["actions"], sort_keys=True, ensure_ascii=False,
            separators=(",", ":")).encode("utf-8")).hexdigest()
        self.assertEqual(doc["content_hash"], expect)

    def test_catalog_version_and_hash_advance_on_new_action(self):  # Req: F313
        c = ApiCatalog()
        self.assertEqual(c.catalog_document()["catalog_version"], 0)
        c.register(self._spec("task", "create"))
        d1 = c.catalog_document()
        c.register(self._spec("task", "cancel"))
        d2 = c.catalog_document()
        self.assertGreater(d2["catalog_version"], d1["catalog_version"])
        self.assertNotEqual(d1["content_hash"], d2["content_hash"])
        with self.assertRaises(ApiError):  # 重复注册拒绝且不漂移
            c.register(self._spec("task", "cancel"))
        self.assertEqual(c.catalog_document(), d2)


class TestEnvelope(unittest.TestCase):
    def test_success_envelope_item_and_outcome(self):  # Req: F313
        self.assertEqual(success("r1", {"item": {"id": "t1"}}),
                         {"ok": True, "result": {"item": {"id": "t1"}},
                          "meta": {"request_id": "r1", "replayed": False}})
        self.assertEqual(success("r2", {"outcome": "queued"})["result"],
                         {"outcome": "queued"})

    def test_replay_keeps_result_echoes_request_id(self):  # Req: F313
        first = success("r1", {"item": 1})
        again = success("r2", first["result"], replayed=True)
        self.assertEqual(again["result"], first["result"])
        self.assertEqual(again["meta"],
                         {"request_id": "r2", "replayed": True})

    def test_list_document_items_with_next_page_token(self):  # Req: F313
        doc = success("r1", {"items": [1, 2], "next_page_token": "n2"})
        self.assertEqual(doc["result"]["items"], [1, 2])
        self.assertEqual(doc["result"]["next_page_token"], "n2")
        self.assertNotIn("ack", doc["result"])  # 不混 mailbox ack cursor
        self.assertNotIn("cursor", doc["result"])

    def test_failure_envelope_from_api_error(self):  # Req: F313
        doc = failure(_err("unauthenticated", "sign in", {"hint": "token"}))
        self.assertEqual(doc, {"ok": False,
                               "error": {"code": "unauthenticated",
                                         "message": "sign in",
                                         "details": {"hint": "token"}},
                               "meta": {"request_id": None,
                                        "replayed": False}})
        doc2 = failure(_err("internal"), request_id="r9")
        self.assertEqual(doc2["meta"]["request_id"], "r9")
        self.assertEqual(doc2["error"]["code"], "internal")


if __name__ == "__main__":
    unittest.main()
