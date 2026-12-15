"""Req: F373 — P3-8 scoped gate artifact reads 测试（TDD 先红后绿）。

模型九字段/id 摘要绑定；get 未知 id null/无客户端路径面；scope 三级矩
阵（单源透传，foreign anomaly 不回传）；双层脱敏（git sha 不误杀）；
tail 0/缺省/1MiB 边界（bytes=原始大小）；只读 meta.json/output.log；
symlink 三闸＋O_NOFOLLOW＋root realpath 边界；anomalies 独立不阻断；
result 三值；过滤先于分页 keyset 稳定；retention 复用 sink（零剪枝/
keep 直通/无 delete）。
"""
import dataclasses
import hashlib
import json
import os
import pathlib
import shutil
import tempfile
import unittest

from agorad.api import ApiError
from agorad.application.artifact import ArtifactService, _within_root
from agorad.model import Role
from agorad.model.artifact import ARTIFACT_TYPE, Artifact, artifact_id

NOW = 1_700_000_000_000
ROOT_ACTOR = "pr-root"


def _expected_id(text):
    """独立按规格公式复算（sha256[:16]）作期望向量。"""
    return "art-" + hashlib.sha256(text.encode()).hexdigest()[:16]


class _Tasks:
    """visible_task_ids 单源桩：回放 (actor, role)→vis 映射并记录调用。"""

    def __init__(self, vis):
        self._vis = {(a, Role(r) if isinstance(r, str) else r): v
                     for (a, r), v in vis.items()}
        self.calls = []

    def visible_task_ids(self, actor, role):
        self.calls.append((actor, role))
        return self._vis.get((actor, role), set())


def _plant(root, tid, run, *, rc=0, failure_kind=None, phase="verify",
           ended_ms=1234, extra=None, log=b"line-1\nline-2\n", meta_raw=None):
    """种一个 gate artifact run 目录（meta.json＋output.log，同 sink 形）。"""
    d = pathlib.Path(root) / tid / run
    d.mkdir(parents=True, exist_ok=True)
    (d / "output.log").write_bytes(log)
    if meta_raw is None:
        meta = {"tid": tid, "phase": phase, "cmd": ["bash", "-lc", "true"],
                "cwd": "/env", "rc": rc, "started_at_ms": 1,
                "ended_at_ms": ended_ms, "duration_s": 0.001,
                "bytes": len(log), "failure_kind": failure_kind,
                "error": None, "extra": extra, "path": str(d),
                "log": str(d / "output.log")}
        meta_raw = json.dumps(meta, ensure_ascii=False).encode()
    (d / "meta.json").write_bytes(meta_raw)
    return d


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.tasks = _Tasks({(ROOT_ACTOR, "root"): None})
        self.svc = ArtifactService(self.root, self.tasks, clock=lambda: NOW)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")


class TestArtifactModel(_Base):
    def _art(self, **kw):
        rp = "ag-1/20260101T000000-verify-0001"
        fields = {"id": _expected_id(rp), "type": ARTIFACT_TYPE,
                  "task_id": "ag-1", "phase": "verify", "result": "ok",
                  "relative_path": rp, "bytes": 7, "metadata": {"rc": 0},
                  "created_at_ms": 1234}
        fields.update(kw)
        return Artifact(**fields)

    def test_nine_fields_frozen(self):  # Req: F373 — 恰九字段无 state/version
        self.assertTrue(Artifact.__dataclass_params__.frozen)
        self.assertEqual(
            [f.name for f in dataclasses.fields(Artifact)],
            ["id", "type", "task_id", "phase", "result", "relative_path",
             "bytes", "metadata", "created_at_ms"])
        self.assertEqual(ARTIFACT_TYPE, "artifact")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            self._art().phase = "review"

    def test_id_derivation_bound(self):  # Req: F373 — 摘要绑定派生单源
        self.assertEqual(_expected_id("ag-1/20260101T000000-verify-0001"),
                         artifact_id("ag-1/20260101T000000-verify-0001"))
        a = self._art()
        self.assertEqual(a.id, _expected_id(a.relative_path))
        self._code(lambda: self._art(id="art-" + "0" * 16),
                   "invalid_argument")

    def test_scalar_invariants(self):  # Req: F373 — bool/错型/形状全拒
        bads = [("id", "art-abc"), ("id", "art-" + "a" * 15),
                ("id", "art-" + "a" * 17), ("id", "ART-" + "a" * 16),
                ("id", "rp-" + "a" * 16),
                ("type", "repo"), ("type", ""),
                ("task_id", ""), ("task_id", 5),
                ("phase", ""),
                ("result", ""),
                ("relative_path", "no-slash"), ("relative_path", "a/b/c"),
                ("relative_path", "/abs/run-x"), ("relative_path", ""),
                ("relative_path", 5),
                ("bytes", True), ("bytes", -1), ("bytes", 1.5),
                ("metadata", []), ("metadata", None), ("metadata", "x"),
                ("created_at_ms", True), ("created_at_ms", 1.5),
                ("created_at_ms", "x")]
        for field, bad in bads:
            with self.subTest(field=field, bad=bad):
                self._code(lambda f=field, b=bad: self._art(**{f: b}),
                           "invalid_argument")
        self.assertEqual(self._art(bytes=0).bytes, 0)  # 0 合法
        self.assertEqual(self._art(metadata={"a": [1, {"b": 2}]}).metadata,
                         {"a": [1, {"b": 2}]})  # 嵌套 dict 合法


class TestArtifactGet(_Base):
    def test_get_happy_nine_keys_plus_tail(self):  # Req: F373
        _plant(self.root, "ag-1", "20260101T000000-verify-0001")
        aid = _expected_id("ag-1/20260101T000000-verify-0001")
        out = self.svc.get(ROOT_ACTOR, "root", aid)
        self.assertEqual(
            sorted(out),
            sorted(["id", "type", "task_id", "phase", "result",
                    "relative_path", "bytes", "metadata", "created_at_ms",
                    "tail"]))
        self.assertEqual(out["type"], "artifact")
        self.assertEqual(out["id"], aid)
        self.assertEqual(out["relative_path"],
                         "ag-1/20260101T000000-verify-0001")
        self.assertEqual(out["phase"], "verify")
        self.assertEqual(out["result"], "ok")
        self.assertEqual(out["bytes"], len(b"line-1\nline-2\n"))
        self.assertEqual(out["created_at_ms"], 1234)
        self.assertEqual(out["tail"], "line-1\nline-2\n")
        self.assertIn("rc", out["metadata"])

    def test_get_unknown_null_and_no_path_surface(self):  # Req: F373
        _plant(self.root, "ag-1", "20260101T000000-verify-0001")
        self.assertIsNone(  # 格式合规未知 id→null（timer 同形）
            self.svc.get(ROOT_ACTOR, "root", "art-" + "0" * 16))
        for bad in ("ag-1", "ag-1/20260101T000000-verify-0001",
                    "20260101T000000-verify-0001", "", None, 5, True,
                    "art-" + "A" * 16, "art-abc", "art-" + "a" * 15 + " "):
            self._code(  # 路径/目录名/错形一律 invalid_argument
                lambda b=bad: self.svc.get(ROOT_ACTOR, "root", b),
                "invalid_argument")
        self._code(  # actor/role 形闸同 task 服务款
            lambda: self.svc.get("", "root", "art-" + "0" * 16),
            "invalid_argument")
        self._code(lambda: self.svc.get(ROOT_ACTOR, "boss",
                                        "art-" + "0" * 16),
                   "invalid_argument")

    def test_scope_three_level_matrix(self):  # Req: F373 — 单源复用三级矩阵
        _plant(self.root, "ag-a", "20260101T000000-verify-0001")
        _plant(self.root, "ag-b", "20260101T000000-verify-0002")
        aid_a = _expected_id("ag-a/20260101T000000-verify-0001")
        aid_b = _expected_id("ag-b/20260101T000000-verify-0002")
        tasks = _Tasks({(ROOT_ACTOR, "root"): None,
                        ("pr-d", "dispatcher"): {"ag-a"},
                        ("pr-w", "worker"): {"ag-a"}})
        svc = ArtifactService(self.root, tasks, clock=lambda: NOW)
        self.assertIsNotNone(svc.get(ROOT_ACTOR, "root", aid_b))
        self.assertIsNotNone(svc.get("pr-d", "dispatcher", aid_a))
        self.assertIsNone(svc.get("pr-d", "dispatcher", aid_b))  # foreign null
        self.assertIsNone(svc.get("pr-w", "worker", aid_b))
        self.assertIsNotNone(svc.get("pr-w", "worker", aid_a))
        self.assertEqual(  # (actor, Role) 原样透传单源——服务不复制闭包
            tasks.calls, [(ROOT_ACTOR, Role.ROOT),
                          ("pr-d", Role.DISPATCHER), ("pr-d", Role.DISPATCHER),
                          ("pr-w", Role.WORKER), ("pr-w", Role.WORKER)])

    def test_metadata_key_redaction_root_view(self):  # Req: F373
        extra = {"token": "t0k3n", "note": {"secret": "s3", "keep": "k"},
                 "arr": [{"credential": "c", "ok": 1}], "Token": "upper"}
        _plant(self.root, "ag-1", "20260101T000000-verify-0001", extra=extra)
        aid = _expected_id("ag-1/20260101T000000-verify-0001")
        md = self.svc.get(ROOT_ACTOR, "root", aid)["metadata"]  # root 同款
        self.assertNotIn("token", md["extra"])
        self.assertNotIn("Token", md["extra"])
        self.assertNotIn("secret", md["extra"]["note"])
        self.assertEqual(md["extra"]["note"]["keep"], "k")
        self.assertNotIn("credential", md["extra"]["arr"][0])
        self.assertEqual(md["extra"]["arr"][0]["ok"], 1)

    def test_tail_value_scrub_assignment_only(self):  # Req: F373
        log = (b"token=abc123\napi-key: zz9\npassword = p@ss word two\n"
               b"GATE_TOKEN=q1w2\nmytoken=keep\n"
               b"git sha 1a2b3c4d5e6f7800 intact\n")
        _plant(self.root, "ag-1", "20260101T000000-verify-0001", log=log)
        aid = _expected_id("ag-1/20260101T000000-verify-0001")
        tail = self.svc.get(ROOT_ACTOR, "root", aid)["tail"]
        self.assertIn("token=[redacted]", tail)
        self.assertIn("api-key: [redacted]", tail)
        self.assertIn("password = [redacted] word two", tail)
        self.assertIn("GATE_TOKEN=[redacted]", tail)  # SNAKE 前缀同样脱敏
        self.assertIn("mytoken=keep", tail)  # 大词内不误杀
        self.assertIn("1a2b3c4d5e6f7800 intact", tail)  # git sha 不误杀
        self.assertNotIn("abc123", tail)

    def test_tail_bounds_and_bytes_original(self):  # Req: F373
        big = b"x" * (1048576 + 100)
        _plant(self.root, "ag-1", "20260101T000000-verify-0001", log=big)
        aid = _expected_id("ag-1/20260101T000000-verify-0001")
        out = self.svc.get(ROOT_ACTOR, "root", aid)  # 缺省 65536
        self.assertEqual(len(out["tail"]), 65536)
        self.assertEqual(out["bytes"], len(big))  # 原始大小非 tail 长度
        out = self.svc.get(ROOT_ACTOR, "root", aid, tail_bytes=1048576)
        self.assertEqual(len(out["tail"]), 1048576)  # 1MiB 上界合法
        out = self.svc.get(ROOT_ACTOR, "root", aid, tail_bytes=0)
        self.assertEqual(out["tail"], "")  # 0＝仅 metadata
        self.assertEqual(out["bytes"], len(big))
        for bad in (-1, 1048577, True, False, 1.5, "x", None):
            self._code(
                lambda b=bad: self.svc.get(ROOT_ACTOR, "root", aid,
                                           tail_bytes=b),
                "invalid_argument")

    def test_created_falls_back_to_clock(self):  # Req: F373 — meta 缺时点
        d = _plant(self.root, "ag-1", "20260101T000000-verify-0001")
        raw = json.loads((d / "meta.json").read_bytes())
        del raw["ended_at_ms"]
        (d / "meta.json").write_bytes(json.dumps(raw).encode())
        out = self.svc.get(ROOT_ACTOR, "root",
                           _expected_id("ag-1/20260101T000000-verify-0001"))
        self.assertEqual(out["created_at_ms"], NOW)  # 回本钟不虚构历史

    def test_symlink_gates_and_anomalies(self):  # Req: F373 — 三闸独立记账
        outside = self.root.parent / "outside-art"
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        _plant(outside, "ag-z", "20260101T000000-verify-9999")
        _plant(self.root, "ag-ok", "20260101T000000-verify-0003")
        (self.root / "ag-link").symlink_to(outside / "ag-z")  # 闸1 任务目录
        (self.root / "ag-ok" / "20260101T000000-verify-0004").mkdir()
        (self.root / "ag-ok" / "20260101T000000-verify-0005").symlink_to(
            outside / "ag-z" / "20260101T000000-verify-9999")  # 闸2 run 目录
        mlink = self.root / "ag-ok" / "20260101T000000-verify-0006"
        mlink.mkdir()
        (mlink / "output.log").write_bytes(b"x")
        (mlink / "meta.json").symlink_to("/nonexistent/m.json")  # 闸3 lstat
        out = self.svc.list(ROOT_ACTOR, "root")
        self.assertEqual([i["relative_path"] for i in out["items"]],
                         ["ag-ok/20260101T000000-verify-0003"])
        anomalies = "\n".join(out["anomalies"])
        self.assertIn("ag-link", anomalies)
        self.assertIn("20260101T000000-verify-0005", anomalies)
        self.assertIn("20260101T000000-verify-0006", anomalies)
        self.assertIsNone(  # get 撞闸形（meta symlink）→ 同形 null
            self.svc.get(ROOT_ACTOR, "root",
                         _expected_id("ag-ok/20260101T000000-verify-0006")))
        loglink = self.root / "ag-ok" / "20260101T000000-verify-0007"
        loglink.mkdir()
        (loglink / "meta.json").write_bytes(
            b'{"phase":"verify","bytes":0,"rc":1}')
        (loglink / "output.log").symlink_to("/nonexistent/t.log")
        out = self.svc.get(ROOT_ACTOR, "root",
                           _expected_id("ag-ok/20260101T000000-verify-0007"))
        self.assertEqual(out["tail"], "")  # log 拒读降级空 tail 不炸面
        self.assertEqual(out["bytes"], 0)

    def test_deep_nested_meta_anomaly_no_crash(self):  # Req: F373 — 评审 R2
        raw = (b'{"phase":"verify","bytes":0,"rc":0,"m":'
               + b'{"x":' * 4000 + b'1' + b'}' * 4000 + b'}')
        _plant(self.root, "ag-1", "20260101T000000-verify-0001", meta_raw=raw)
        out = self.svc.list(ROOT_ACTOR, "root")  # 深嵌套→anomaly 不炸面
        self.assertEqual(out["items"], [])
        self.assertTrue(any("嵌套过深" in a for a in out["anomalies"]))
        self.assertIsNone(self.svc.get(  # get 同形 null 不崩
            ROOT_ACTOR, "root",
            _expected_id("ag-1/20260101T000000-verify-0001")))

    def test_log_fifo_no_hang_gate(self):  # Req: F373 — 评审 R2 C-F1
        d = _plant(self.root, "ag-1", "20260101T000000-verify-0001")
        os.unlink(d / "output.log")
        os.mkfifo(d / "output.log")  # 非常规文件——S_ISREG 闸拒读不挂起
        out = self.svc.get(ROOT_ACTOR, "root",
                           _expected_id("ag-1/20260101T000000-verify-0001"))
        self.assertEqual(out["tail"], "")
        self.assertEqual(out["bytes"], len(b"line-1\nline-2\n"))

    def test_realpath_containment_predicate(self):  # Req: F373 — root 边界
        root = pathlib.Path("/srv/root")
        self.assertTrue(_within_root(root, root / "t" / "r"))
        self.assertFalse(_within_root(root, pathlib.Path("/srv/root2/x")))
        self.assertFalse(_within_root(root, pathlib.Path("/srv/other")))
        self.assertFalse(_within_root(root, root))  # run==root 本身越界

    def test_only_meta_and_log_touched(self):  # Req: F373 — 零额外文件读取
        d = _plant(self.root, "ag-1", "20260101T000000-verify-0001")
        (d / "sidecar.txt").write_bytes(b"TOPSECRET-SIDECAR")
        out = self.svc.get(ROOT_ACTOR, "root",
                           _expected_id("ag-1/20260101T000000-verify-0001"))
        self.assertNotIn("TOPSECRET", json.dumps(out))

    def test_root_oserror_swallowed(self):  # Req: F373 — root 不可扫描不 raise
        svc = ArtifactService(self.root / "missing-root", self.tasks,
                              clock=lambda: NOW)
        out = svc.list(ROOT_ACTOR, "root")
        self.assertEqual(out["items"], [])
        self.assertTrue(out["anomalies"])
        self.assertIsNone(svc.get(ROOT_ACTOR, "root", "art-" + "0" * 16))

    def test_unreadable_task_dir_isolated(self):  # Req: F373 — OSError 不阻断
        if os.geteuid() == 0:
            self.skipTest("root 下 chmod 失效")
        _plant(self.root, "ag-ok", "20260101T000000-verify-0001")
        locked = self.root / "ag-lock"
        locked.mkdir()
        locked.chmod(0o000)
        self.addCleanup(locked.chmod, 0o700)
        out = self.svc.list(ROOT_ACTOR, "root")
        self.assertEqual([i["task_id"] for i in out["items"]], ["ag-ok"])
        self.assertTrue(out["anomalies"])


class TestArtifactList(_Base):
    def test_result_vocabulary_three_values(self):  # Req: F373
        _plant(self.root, "ag-1", "20260101T000001-verify-0001", rc=0)
        _plant(self.root, "ag-1", "20260101T000002-verify-0002", rc=1,
               failure_kind="timeout")
        _plant(self.root, "ag-1", "20260101T000003-verify-0003", rc=1,
               failure_kind=None)
        got = {i["relative_path"].rsplit("/", 1)[-1]: i["result"]
               for i in self.svc.list(ROOT_ACTOR, "root")["items"]}
        self.assertEqual(got["20260101T000001-verify-0001"], "ok")
        self.assertEqual(got["20260101T000002-verify-0002"], "timeout")
        self.assertEqual(got["20260101T000003-verify-0003"], "failed")

    def test_anomalies_shapes_not_in_items(self):  # Req: F373
        _plant(self.root, "ag-ok", "20260101T000000-verify-0001")
        (self.root / "ag-ok" / "junk").mkdir()  # 非 <ts>-<phase>-<seq>
        (self.root / "ag-ok" / "20260101T000000-verify-0002").mkdir()  # 缺meta
        bad = self.root / "ag-ok" / "20260101T000000-verify-0003"
        bad.mkdir()
        (bad / "meta.json").write_bytes(b"{oops")  # 不可解析
        nodict = self.root / "ag-ok" / "20260101T000000-verify-0004"
        nodict.mkdir()
        (nodict / "meta.json").write_bytes(b"[]")  # 非 JSON object
        out = self.svc.list(ROOT_ACTOR, "root")
        self.assertEqual(len(out["items"]), 1)
        self.assertEqual(len(out["anomalies"]), 4)
        joined = "\n".join(out["anomalies"])
        for frag in ("junk", "verify-0002", "verify-0003", "verify-0004"):
            self.assertIn(frag, joined)

    def test_order_and_filter_before_pagination(self):  # Req: F373
        _plant(self.root, "ag-b", "20260101T000004-verify-0009")
        _plant(self.root, "ag-a", "20260101T000002-review-0002",
               phase="review", rc=1, failure_kind="timeout")
        _plant(self.root, "ag-a", "20260101T000003-verify-0003", rc=1,
               failure_kind=None)
        out = self.svc.list(ROOT_ACTOR, "root")  # (task_id,rel) 升序
        self.assertEqual([i["relative_path"] for i in out["items"]],
                         ["ag-a/20260101T000002-review-0002",
                          "ag-a/20260101T000003-verify-0003",
                          "ag-b/20260101T000004-verify-0009"])
        self.assertEqual(len(self.svc.list(ROOT_ACTOR, "root",
                                           phase="verify")["items"]), 2)
        self.assertEqual(len(self.svc.list(ROOT_ACTOR, "root",
                                           task_id="ag-a")["items"]), 2)
        self.assertEqual(
            [i["result"] for i in
             self.svc.list(ROOT_ACTOR, "root", result="timeout")["items"]],
            ["timeout"])
        seen, token = [], None  # 过滤后分页：limit 1 走页收齐全量过滤项
        for _ in range(5):
            out = self.svc.list(ROOT_ACTOR, "root", phase="verify", limit=1,
                                page_token=token)
            seen += [i["relative_path"] for i in out["items"]]
            token = out["next_page_token"]
            if token is None:
                break
        self.assertEqual(sorted(seen),
                         ["ag-a/20260101T000003-verify-0003",
                          "ag-b/20260101T000004-verify-0009"])

    def test_keyset_token_strict_and_stable(self):  # Req: F373
        rels = []
        for n in (1, 2, 3):
            run = f"20260101T00000{n}-verify-{n:04d}"
            _plant(self.root, "ag-1", run)
            rels.append(f"ag-1/{run}")
        out = self.svc.list(ROOT_ACTOR, "root", limit=2)
        self.assertEqual([i["relative_path"] for i in out["items"]], rels[:2])
        token = out["next_page_token"]
        self.assertEqual(token, rels[1])  # token=末行 relative_run_dir
        again = self.svc.list(ROOT_ACTOR, "root", limit=2, page_token=token)
        self.assertEqual([i["relative_path"] for i in again["items"]],
                         [rels[2]])  # 严格 > 且回放稳定
        self.assertIsNone(again["next_page_token"])

    def test_keyset_dash_prefix_tid_no_starvation(self):  # Req: F373
        # tid 含 '-' 前缀形：rel 纯串序≠(task_id,rel) 序——keyset 须对齐排序
        planted = set()
        for tid in ("ag-x", "ag-x-y"):
            for n in (1, 2):
                run = f"20260101T00000{n}-verify-{n:04d}"
                _plant(self.root, tid, run)
                planted.add(f"{tid}/{run}")
        seen, token = [], None
        for _ in range(5):
            out = self.svc.list(ROOT_ACTOR, "root", limit=2,
                                page_token=token)
            seen += [i["relative_path"] for i in out["items"]]
            token = out["next_page_token"]
            if token is None:
                break
        self.assertEqual(len(seen), 4, f"漏项/饥饿: {seen}")
        self.assertEqual(set(seen), planted)
        self.assertEqual(len(set(seen)), len(seen))  # 无重复回放

    def test_list_scope_foreign_skipped(self):  # Req: F373
        _plant(self.root, "ag-a", "20260101T000000-verify-0001")
        _plant(self.root, "ag-b", "20260101T000000-verify-0002")
        svc = ArtifactService(
            self.root, _Tasks({("pr-d", "dispatcher"): {"ag-a"}}),
            clock=lambda: NOW)
        out = svc.list("pr-d", "dispatcher")
        self.assertEqual([i["task_id"] for i in out["items"]], ["ag-a"])
        (self.root / "ag-b" / "junk").mkdir()  # foreign 异常不越 scope 回传
        (self.root / "ag-a" / "junk").mkdir()  # in-scope 异常照常可见
        joined = "\n".join(svc.list("pr-d", "dispatcher")["anomalies"])
        self.assertIn("ag-a/junk", joined)
        self.assertNotIn("ag-b", joined)
        out = svc.list("pr-d", "dispatcher", task_id="ag-b")  # foreign 空页
        self.assertEqual(out["items"], [])
        self.assertIsNone(out["next_page_token"])
        self.assertEqual(  # 边界 limit=50 合法
            len(svc.list("pr-d", "dispatcher", limit=50)["items"]), 1)
    def test_list_param_gates(self):  # Req: F373
        for kw in ({"task_id": ""}, {"phase": ""}, {"result": ""},
                   {"limit": 0}, {"limit": 51}, {"limit": True},
                   {"limit": 1.5}, {"page_token": ""}, {"page_token": 5}):
            self._code(lambda k=kw: self.svc.list(ROOT_ACTOR, "root", **k),
                       "invalid_argument")


class TestMetaSizeGate(_Base):
    """Req: F378 加固——meta.json 超 1MiB 读前体积闸（st_size＞cap 零读）。"""

    def test_oversized_meta_rejected_unread(self):  # Req: F378
        from agorad.application.artifact import _META_MAX_BYTES
        big = b'{"k":"' + b"x" * (_META_MAX_BYTES + 8) + b'"}'
        _plant(self.root, "ag-1", "20260101T000000-verify-0001", log=b"t")
        run = _plant(self.root, "ag-1", "20260101T000001-verify-0002",
                     log=b"t")
        (run / "meta.json").write_bytes(big)  # 合法 JSON 但 >1MiB
        # 正常 run 不受闸影响（get/tail 照常）
        ok = self.svc.get(ROOT_ACTOR, "root",
                          _expected_id("ag-1/20260101T000000-verify-0001"))
        self.assertEqual(ok["tail"], "t")
        # 超限 run：get 同形 null；list anomalies 点名超限（闸在
        # json.loads 之前——消息含 cap 值即零读证据，不 OOM）
        self.assertIsNone(self.svc.get(
            ROOT_ACTOR, "root",
            _expected_id("ag-1/20260101T000001-verify-0002")))
        out = self.svc.list(ROOT_ACTOR, "root")
        self.assertEqual([i["id"] for i in out["items"]],
                         [_expected_id("ag-1/20260101T000000-verify-0001")])
        self.assertEqual(len(out["anomalies"]), 1)
        self.assertIn(str(_META_MAX_BYTES), out["anomalies"][0])


class TestRetention(_Base):
    def test_maintain_reuses_sink_keep_prune(self):  # Req: F373/F291
        for n in (1, 2, 3):
            _plant(self.root, "ag-1", f"20260101T00000{n}-verify-{n:04d}")
        svc = ArtifactService(self.root, self.tasks, keep=2,
                              clock=lambda: NOW)
        svc.maintain_retention()  # sink 构造期收敛＋latest keep 剪枝
        left = sorted(p.name for p in (self.root / "ag-1").iterdir())
        self.assertEqual(len(left), 2)
        self.assertNotIn("20260101T000001-verify-0001", left)  # 剪最旧

    def test_keep_invalid_passthrough(self):  # Req: F373 — ValueError 直通
        for keep in (0, -3):
            with self.assertRaises(ValueError):
                ArtifactService(self.root, self.tasks,
                                keep=keep).maintain_retention()

    def test_get_list_zero_prune_no_delete(self):  # Req: F373 — 读面零剪枝
        runs = [f"20260101T00000{n}-verify-{n:04d}" for n in (1, 2)]
        for run in runs:
            _plant(self.root, "ag-1", run)
        self.svc.list(ROOT_ACTOR, "root")
        self.svc.get(ROOT_ACTOR, "root", _expected_id(f"ag-1/{runs[0]}"))
        self.assertEqual(
            sorted(p.name for p in (self.root / "ag-1").iterdir()),
            sorted(runs))
        self.assertFalse(hasattr(self.svc, "delete"))  # 无用户 delete 面
