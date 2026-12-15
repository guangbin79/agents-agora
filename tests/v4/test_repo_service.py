"""Req: F372 — P3-7 RepoState/v4-repos 全版本族/RepoService 测试（TDD 先红后绿）。

模型：七字段恰一/frozen/type 恒 repo/id=rp-<sha256(canonical path)[:16]>
绑定、normalize 单源（绝对路径、os.path.normpath 词法折叠、realpath 禁用
——零 I/O symlink 不翻身份、非 str/空串/控制字符/相对路径拒）、dormant
严格 bool、version/时间戳 int bool 拒。
store：objects/v4-repos 独立全版本族——store 派号、latest/versions/
at_version、读侧契约闸 StorageError、对象头/路径族、data id/version/path
与路径 fail-closed、深拷贝、毒写入拒且重开零 corruption、无 tombstone 面。
service：get 缺记录 None（不抛 not_found、不合成默认态/时间戳）、list＝
registry∪任务 project_dir 并集恰三键（registry 行用持久 dormant/task 派
生行 dormant=false）、active_tasks 按 canonical project_dir 聚合非终态数
（终态单源 domain.FROZEN_TASK_STATES——done/verify_failed/blocked/reopened
均 active）、排序 (path,id) keyset token=末行 path、limit 1..50 bool 拒、
零写、同仓不裂身份、worktree 不继承主仓休眠；set_dormant 仅 root（外层
拒零 operation＋UoW 内 _Fail 复核 path/role/version）、CAS ev 恒必填、
缺记录有效 version=0、同值/缺记录 set false 零写零 bump 但审计落账、
异值 v+1 created_at 保留 updated_at 推进、UoW 漂移回滚零账、同 op 重放
首结果、不写 $AGORA_HOME/.agora/inactive-repos、不接生产（catalog/
transport 零 repo 动作、model/application __init__ 零登记）。
"""
import dataclasses
import hashlib
import json
import os
import re
import shutil
import tempfile
import unittest

import agorad.application
import agorad.model
from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.application.repo import RepoService, data_to_repo, repo_to_data
from agorad.gitstore import GitStore, NoActiveUnitOfWork, StorageError
from agorad.model.repo import RepoState, normalize, repo_id
from tests import v3_harness as harness

NOW = 1_700_000_000_000


def _rid(path):
    return repo_id(path)


def _rid_of(path):
    """测试助手 id 派生：毒 path 形（不可 encode）配哑 id——store path
    闸先拒，id 形状不影响判定。"""
    if isinstance(path, str):
        try:
            return repo_id(path)
        except UnicodeEncodeError:
            pass
    return "rp-" + "0" * 16


def _rs(**kw):
    path = kw.pop("path", "/repos/main")
    fields = {"type": "repo", "path": path, "dormant": False,
              "version": 3, "created_at_ms": 1, "updated_at_ms": 2}
    fields.update(kw)
    fields.setdefault("id", _rid_of(fields["path"]))
    return RepoState(**fields)


def _repo_dict(path="/repos/main", **kw):
    d = {"type": "repo", "path": path, "dormant": False, "version": 0,
         "created_at_ms": 1, "updated_at_ms": 2}
    d.update(kw)
    d.setdefault("id", _rid_of(d["path"]))
    return d


def _task(n, project_dir, state="running"):
    return {"id": f"tk-{n:016d}", "state": state, "title": "t", "goal": "g",
            "owner_principal_id": "pr-root", "version": 0,
            "project_dir": project_dir, "created_at_ms": 1,
            "updated_at_ms": 1}


def _v4_paths(state_path):
    paths = harness.GitJournalObserver(state_path).paths()
    return sorted(p for p in paths
                  if p.startswith("objects/v4-repos/"))


class TestRepoModel(unittest.TestCase):
    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def test_seven_fields_frozen_type_id_digest(self):  # Req: F372
        self.assertTrue(RepoState.__dataclass_params__.frozen)
        self.assertEqual(
            [f.name for f in dataclasses.fields(RepoState)],
            ["id", "type", "path", "dormant", "version", "created_at_ms",
             "updated_at_ms"])
        r = _rs()
        self.assertEqual((r.type, r.id, r.dormant, r.version),
                         ("repo", repo_id("/repos/main"), False, 3))
        self.assertEqual(repo_id("/repos/main"),
                         "rp-" + hashlib.sha256(
                             b"/repos/main").hexdigest()[:16])
        self.assertEqual(_rs(version=0).version, 0)  # 0＝待 store 分配
        with self.assertRaises(AttributeError):
            r.dormant = True  # frozen 不可变

    def test_scalar_and_binding_invariants(self):  # Req: F372 — bool 拒
        bads = [("type", "repository"), ("type", 5),
                ("id", "wp-0000000000000001"), ("id", "rp-GHIJ"),
                ("id", repo_id("/repos/other")),  # id 与 path 摘要不绑
                ("path", ""), ("path", "repos/main"),  # 相对路径拒
                ("path", "/repos//main"),  # 非 canonical
                ("path", "/repos/./main"),
                ("path", "/repos/main/"),  # 尾 / 非 canonical
                ("path", "/repos/../repos/main"),  # .. 折叠形非 canonical
                ("path", "//repos/main"),  # 前导双斜杠非 canonical（折后异形）
                ("path", 5), ("path", None),
                ("dormant", 0), ("dormant", 1), ("dormant", None),
                ("dormant", "false"),
                ("version", True), ("version", -1), ("version", 1.0),
                ("created_at_ms", True), ("created_at_ms", 1.5),
                ("updated_at_ms", False), ("updated_at_ms", "1")]
        for field, bad in bads:
            with self.subTest(field=field, bad=bad):
                self._code(lambda f=field, b=bad: _rs(**{f: b}),
                           "invalid_argument")

    def test_normalize_single_source(self):  # Req: F372
        self.assertEqual(normalize("/repos/main"), "/repos/main")
        self.assertEqual(normalize("/repos/./main"), "/repos/main")
        self.assertEqual(normalize("/repos//main"), "/repos/main")
        self.assertEqual(normalize("/repos/main/"), "/repos/main")
        self.assertEqual(normalize("/repos/../repos/main"), "/repos/main")
        self.assertEqual(normalize("/repos/../else"), "/else")
        self.assertEqual(normalize("//repos/main"), "/repos/main")  # POSIX
        # normpath 恰保留双斜杠开头——单源折一同身份（ocr round-1）
        # 同仓不裂身份：变体形与 canonical 同 id
        self.assertEqual(repo_id(normalize("/x/./y")), repo_id("/x/y"))
        bads = ["", "repos/main", "./repos/main", "../repos", "repos",
                "/repos\n/main", "/re\tpos", "/a\x07b", "/a\x85b",
                "/a\ud800b",  # 孤代理拒（同 wiki normalize 单源闸）
                5, None, True]
        for bad in bads:
            with self.subTest(bad=bad):
                self._code(lambda b=bad: normalize(b), "invalid_argument")

    def test_normalize_no_realpath_symlink_identity(self):  # Req: F372
        # 禁 realpath：零 I/O——symlink 路径词法折叠后原样返回，不翻身份
        root = tempfile.mkdtemp(prefix="agora-f372-")
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        real = os.path.join(root, "real")
        link = os.path.join(root, "link")
        os.mkdir(real)
        os.symlink(real, link)
        self.assertEqual(normalize(link), link)  # symlink 不翻身份
        self.assertNotEqual(normalize(link), os.path.realpath(link))

    def test_data_roundtrip(self):  # Req: F372 — 模型→dict→模型
        d = repo_to_data(_rs(version=9))
        self.assertEqual(d["version"], 0)  # 恒 0＝待 store 派号
        self.assertEqual(data_to_repo(d).path, "/repos/main")
        self.assertEqual(data_to_repo(repo_to_data(_rs())),
                         _rs(version=0))  # version 恒折 0（待 store 派号）


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.repos = RepoService(self.store, self.ops,
                                 clock=lambda: self.now)
        with self.store.uow():
            for pid, role in (("pr-w1", "worker"), ("pr-d1", "dispatcher"),
                              ("pr-root", "root")):
                self.store.put_principal(pid, role)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _no_op(self, actor, action, op):
        self.assertIsNone(self.store.get_operation(actor, action, op),
                          f"零 operation 违例: {action}/{op}")

    def _put_row(self, path="/repos/main", **kw):
        with self.store.uow():
            return self.store.put_repo_v4(_repo_dict(path=path, **kw))

    def _put_task(self, n, project_dir, state="running"):
        with self.store.uow():
            self.store.put_task_v4(_task(n, project_dir, state))


class TestRepoStore(_Base):
    def test_put_allocates_versions_input_untouched(self):  # Req: F372
        with self.assertRaises(NoActiveUnitOfWork):
            self.store.put_repo_v4(_repo_dict())
        d = _repo_dict()
        with self.store.uow():
            out = self.store.put_repo_v4(d)
        self.assertEqual(out["version"], 1)  # store 派正 int 版本
        self.assertEqual(d["version"], 0)  # 输入 dict 不被改写
        with self.store.uow():
            self.assertEqual(
                self.store.put_repo_v4(_repo_dict(dormant=True))["version"],
                2)
        self.assertTrue(self.store.get_repo_v4(
            _rid("/repos/main"))["dormant"])

    def test_object_path_family_and_header(self):  # Req: F372
        self._put_row()
        self._put_row(dormant=True)
        rid = _rid("/repos/main")
        paths = _v4_paths(self.home.state)
        pat = re.compile(
            r"^objects/v4-repos/[0-9a-f]{2}/[0-9a-f]{2}/"
            + re.escape(rid) + r"/[0-9]{20}\.json$")
        for p in paths:
            self.assertRegex(p, pat)
        vs = sorted(int(p.rsplit("/", 1)[1][:20]) for p in paths)
        self.assertEqual(vs, [1, 2])  # 全版本驻留每版本恰一对象
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual((blob["kind"], blob["id"], blob["data"]["id"],
                          blob["data"]["version"]),
                         ("v4_repo", rid, rid, 1))

    def test_latest_all_versions_at_version(self):  # Req: F372
        self._put_row("/repos/b")
        self._put_row("/repos/a")
        self._put_row("/repos/a", dormant=True)
        self.assertEqual(self.store.get_repo_v4(
            _rid("/repos/a"))["version"], 2)  # 最新
        self.assertEqual(self.store.get_repo_v4(
            _rid("/repos/b"))["path"], "/repos/b")
        self.assertIsNone(self.store.get_repo_v4("rp-" + "0" * 16))
        rows = self.store.repos_v4_all()
        self.assertEqual([r["id"] for r in rows],
                         sorted(r["id"] for r in rows))  # id 升序
        self.assertEqual(sorted(r["path"] for r in rows),
                         ["/repos/a", "/repos/b"])
        self.assertEqual(
            self.store.repo_v4_versions(_rid("/repos/a")),
            [{"version": 1, "dormant": False, "updated_at_ms": 2},
             {"version": 2, "dormant": True, "updated_at_ms": 2}])
        v1 = self.store.repo_v4_at_version(_rid("/repos/a"), 1)
        self.assertEqual((v1["dormant"], v1["version"]), (False, 1))
        for missing in (0, 3, -1, True, "1", 1.0):  # 非 int 版本 → None
            self.assertIsNone(self.store.repo_v4_at_version(
                _rid("/repos/a"), missing))
        self.assertIsNone(self.store.repo_v4_at_version(
            "rp-" + "0" * 16, 1))

    def test_close_reopen_full_family(self):  # Req: F372
        self._put_row()
        self._put_row(dormant=True)
        rid = _rid("/repos/main")
        fresh = self.reopen()
        self.assertEqual([v["version"] for v in
                          fresh.repo_v4_versions(rid)], [1, 2])
        self.assertEqual(fresh.get_repo_v4(rid)["dormant"], True)
        self.assertEqual(fresh.repo_v4_at_version(rid, 1)["dormant"], False)
        with fresh.uow():  # 重开后版本接续不重号（全生命周期单调）
            self.assertEqual(fresh.put_repo_v4(
                _repo_dict(dormant=False))["version"], 3)

    def test_overlay_and_deep_copy(self):  # Req: F372
        self._put_row()
        rid = _rid("/repos/main")
        with self.store.uow():
            row = self.store.put_repo_v4(_repo_dict(dormant=True))
            row["dormant"] = False  # 改返回值不穿内里
        self.assertTrue(self.store.get_repo_v4(rid)["dormant"])
        got = self.store.get_repo_v4(rid)
        got["path"] = "/tampered"
        self.assertEqual(self.store.get_repo_v4(rid)["path"], "/repos/main")

    def test_rejects_poison_writes_without_corruption(self):  # Req: F372
        bads = [dict(_repo_dict(), extra=1),  # 未知键
                {k: v for k, v in _repo_dict().items() if k != "path"},
                _repo_dict(type="repository"),
                _repo_dict(id="rp-GHIJ"),
                _repo_dict(id=repo_id("/repos/other")),  # id≠path 摘要
                _repo_dict(path="repos/main"),  # 相对路径
                _repo_dict(path="/repos//main"),  # 非 canonical
                _repo_dict(path="/repos/./main"),
                _repo_dict(path="/repos/main/"),  # 尾 /
                _repo_dict(path="//repos/main"),  # 前导双斜杠非 canonical
                _repo_dict(path="/tmp/x\ny"),  # 控制字符（C-1 闸镜像）
                _repo_dict(path="/a\ud800b"),  # 孤代理（encode 面）
                _repo_dict(dormant=1),
                _repo_dict(dormant="false"),
                _repo_dict(version=True),
                _repo_dict(version=1),  # put 恒 version=0 待派号
                _repo_dict(created_at_ms=True),
                _repo_dict(updated_at_ms=1.5)]
        for bad in bads:
            with (self.subTest(bad=str(sorted(bad))[:60]),
                  self.assertRaises(StorageError), self.store.uow()):
                self.store.put_repo_v4(bad)
        self.assertEqual(_v4_paths(self.home.state), [])  # 零对象入账
        fresh = self.reopen()  # 重开零 corruption
        self.assertEqual(fresh.repos_v4_all(), [])

    def test_read_side_gate(self):  # Req: F372 — 读侧不匹配拒
        self._put_row()
        rid = _rid("/repos/main")
        poisoned = dict(self.store.get_repo_v4(rid), dormant="false")
        snap = dict(self.store._snap)
        rows = dict(snap["v4_repos"])
        rows[rid] = {1: poisoned}  # 白箱播种毒行（绕过 put 闸）
        snap["v4_repos"] = rows
        self.store._snap = snap
        for name, read in (("get", lambda: self.store.get_repo_v4(rid)),
                           ("all", lambda: self.store.repos_v4_all()),
                           ("at", lambda: self.store.repo_v4_at_version(
                               rid, 1))):
            with self.subTest(read=name), self.assertRaises(StorageError):
                read()


class TestRepoService(_Base):
    # ---- get ----

    def test_get_missing_none_and_single_source(self):  # Req: F372
        self.assertIsNone(self.repos.get("/repos/absent"))  # 不抛 not_found
        self._code(lambda: self.repos.get("repos/relative"),
                   "invalid_argument")  # 入参同闸
        self._put_row()
        got = self.repos.get("/repos/./main")  # 归一后同身份
        self.assertIsNotNone(got)
        self.assertIsNotNone(self.repos.get("//repos/main"))  # 双斜杠同身份
        self.assertEqual(set(got),
                         {"id", "type", "path", "dormant", "version",
                          "created_at_ms", "updated_at_ms"})  # 七键恰一
        self.assertEqual((got["path"], got["id"]),
                         ("/repos/main", _rid("/repos/main")))

    # ---- set_dormant：写面 ----

    def test_set_dormant_happy_and_field_semantics(self):  # Req: F372
        out = self.repos.set_dormant("pr-root", "root", "/repos/main",
                                     True, expected_version=0,
                                     operation_id="op-1")
        self.assertEqual(set(out),
                         {"id", "type", "path", "dormant",
                          "version"})  # 缺记录无时间戳——五键有效态
        self.assertEqual((out["dormant"], out["version"]), (True, 1))
        rec = self.store.get_operation("pr-root", "repo_set_dormant", "op-1")
        self.assertIsNotNone(rec)  # 审计入账
        got = self.repos.get("/repos/main")
        self.assertEqual((got["version"], got["created_at_ms"],
                          got["updated_at_ms"]), (1, NOW, NOW))
        self.now = NOW + 5
        out = self.repos.set_dormant("pr-root", "root", "/repos/main",
                                     False, expected_version=1,
                                     operation_id="op-2")
        self.assertEqual((out["dormant"], out["version"]), (False, 2))
        got = self.repos.get("/repos/main")
        self.assertEqual(got["created_at_ms"], NOW)  # created_at 保留
        self.assertEqual(got["updated_at_ms"], NOW + 5)  # updated_at 推进

    def test_set_dormant_argument_gates_zero_operation(self):  # Req: F372
        for ev in (None, True, False, "0", 1.0):
            with self.subTest(ev=ev):
                self._code(lambda e=ev: self.repos.set_dormant(
                    "pr-root", "root", "/repos/main", True,
                    expected_version=e, operation_id="op-ev"),
                    "invalid_argument")
                self._no_op("pr-root", "repo_set_dormant", "op-ev")
        for bad in (1, 0, "true", None):
            with self.subTest(dormant=bad):
                self._code(lambda b=bad: self.repos.set_dormant(
                    "pr-root", "root", "/repos/main", b,
                    expected_version=0, operation_id="op-db"),
                    "invalid_argument")
                self._no_op("pr-root", "repo_set_dormant", "op-db")
        for bad in ("", "a:b", 5, None):
            with self.subTest(opid=bad):
                self._code(lambda b=bad: self.repos.set_dormant(
                    "pr-root", "root", "/repos/main", True,
                    expected_version=0, operation_id=b), "invalid_argument")
        self._code(lambda: self.repos.set_dormant(
            "", "root", "/repos/main", True, expected_version=0,
            operation_id="op-actor"), "invalid_argument")  # actor 空拒
        self._code(lambda: self.repos.set_dormant(
            "pr-root", "root", "relative/path", True, expected_version=0,
            operation_id="op-path"), "invalid_argument")  # path 同闸
        self._code(lambda: self.repos.set_dormant(
            "pr-root", "nobody", "/repos/main", True, expected_version=0,
            operation_id="op-role"), "invalid_argument")
        self._no_op("pr-root", "repo_set_dormant", "op-role")

    def test_set_dormant_root_only_outer_zero_operation(self):  # Req: F372
        for actor, role in (("pr-d1", "dispatcher"), ("pr-w1", "worker")):
            with self.subTest(actor=actor):
                self._code(lambda a=actor, r=role: self.repos.set_dormant(
                    a, r, "/repos/main", True, expected_version=0,
                    operation_id="op-x"), "unauthorized")
                self._no_op(actor, "repo_set_dormant", "op-x")
        self.assertIsNone(self.repos.get("/repos/main"))  # 零写

    def test_set_dormant_cas(self):  # Req: F372
        self._code(lambda: self.repos.set_dormant(  # 缺记录有效 0：ev≠0 拒
            "pr-root", "root", "/repos/main", True, expected_version=1,
            operation_id="op-1"), "version_conflict")
        self._no_op("pr-root", "repo_set_dormant", "op-1")
        self.assertEqual(_v4_paths(self.home.state), [])  # 冲突零账
        self.repos.set_dormant("pr-root", "root", "/repos/main", True,
                               expected_version=0, operation_id="op-2")
        self._code(lambda: self.repos.set_dormant(  # 在案 v1：ev=0 拒
            "pr-root", "root", "/repos/main", False, expected_version=0,
            operation_id="op-3"), "version_conflict")
        self._no_op("pr-root", "repo_set_dormant", "op-3")
        self.assertEqual(len(_v4_paths(self.home.state)), 1)  # 零新对象

    def test_set_dormant_same_value_zero_write_audit(self):  # Req: F372
        self.repos.set_dormant("pr-root", "root", "/repos/main", True,
                               expected_version=0, operation_id="op-1")
        self.now = NOW + 5
        out = self.repos.set_dormant("pr-root", "root", "/repos/main",
                                     True, expected_version=1,
                                     operation_id="op-2")  # 同值
        self.assertEqual((out["dormant"], out["version"]), (True, 1))
        got = self.repos.get("/repos/main")
        self.assertEqual((got["version"], got["updated_at_ms"]),
                         (1, NOW))  # 零 bump updated_at 不动
        self.assertIsNotNone(self.store.get_operation(
            "pr-root", "repo_set_dormant", "op-2"))  # 审计照常落账
        self.assertEqual(len(_v4_paths(self.home.state)), 1)  # 零新版本

    def test_set_dormant_missing_false_zero_write_audit(self):  # Req: F372
        out = self.repos.set_dormant("pr-root", "root", "/repos/main",
                                     False, expected_version=0,
                                     operation_id="op-1")
        self.assertEqual((out["dormant"], out["version"]), (False, 0))
        self.assertIsNone(self.repos.get("/repos/main"))  # 零记录不合成
        self.assertIsNotNone(self.store.get_operation(
            "pr-root", "repo_set_dormant", "op-1"))  # 审计落账
        self.assertEqual(_v4_paths(self.home.state), [])  # 零对象
        self.assertFalse(os.path.exists(  # 不写 inactive-repos 盘面
            os.path.join(str(self.home.agora), "inactive-repos")))

    def test_set_dormant_replay_first_result(self):  # Req: F372
        first = self.repos.set_dormant("pr-root", "root", "/repos/main",
                                       True, expected_version=0,
                                       operation_id="op-1")
        again = self.repos.set_dormant("pr-root", "root", "/repos/main",
                                       True, expected_version=0,
                                       operation_id="op-1")
        self.assertEqual(again, first)  # 同 op 重放首结果
        self.assertEqual([v["version"] for v in self.store.repo_v4_versions(
            _rid("/repos/main"))], [1])  # 重放零新版本

    def test_set_dormant_uow_drift_rollback(self):  # Req: F372
        self.repos.set_dormant("pr-root", "root", "/repos/main", True,
                               expected_version=0, operation_id="op-0")
        calls = {"n": 0}
        real = self.store.get_repo_v4

        def flaky(rid):  # CAS 窗报缺记录、mutate 内重读见在案——漂移窗
            calls["n"] += 1
            return None if calls["n"] == 1 else real(rid)

        self.store.get_repo_v4 = flaky
        self._code(lambda: self.repos.set_dormant(
            "pr-root", "root", "/repos/main", False, expected_version=0,
            operation_id="op-1"), "version_conflict")
        self.store.get_repo_v4 = real
        self._no_op("pr-root", "repo_set_dormant", "op-1")  # 回滚零账
        got = self.repos.get("/repos/main")
        self.assertEqual((got["version"], got["dormant"]), (1, True))
        self.assertEqual(len(_v4_paths(self.home.state)), 1)  # 零新对象

    # ---- list：并集投影 ----

    def test_list_union_rows_three_keys_and_dormant_semantics(self):
        # Req: F372 — registry 持久 dormant / task 派生 false / 恰三键
        self.repos.set_dormant("pr-root", "root", "/repos/a", True,
                               expected_version=0, operation_id="op-1")
        self._put_task(1, "/repos/a", "running")   # active
        self._put_task(2, "/repos/a", "done")      # active（终态单源外）
        self._put_task(3, "/repos/a", "blocked")   # active
        self._put_task(4, "/repos/a", "closed")    # 终态排除
        self._put_task(5, "/repos/a", "merged")    # 终态排除
        self._put_task(6, "/repos/b", "verify_failed")  # active
        self._put_task(7, "/repos/c", "reopened")  # active
        self._put_task(8, "/repos/c", "cancelled")  # 终态排除
        page = self.repos.list()
        self.assertEqual(
            [r["path"] for r in page["items"]],
            ["/repos/a", "/repos/b", "/repos/c"])  # path 升序
        rows = {r["path"]: r for r in page["items"]}
        for r in rows.values():
            self.assertEqual(set(r),
                             {"path", "dormant", "active_tasks"})  # 恰三键
        self.assertEqual(rows["/repos/a"]["dormant"], True)  # 持久 dormant
        self.assertEqual(rows["/repos/a"]["active_tasks"], 3)
        self.assertEqual(rows["/repos/b"]["dormant"], False)  # 派生行
        self.assertEqual(rows["/repos/b"]["active_tasks"], 1)
        self.assertEqual(rows["/repos/c"]["dormant"], False)
        self.assertEqual(rows["/repos/c"]["active_tasks"], 1)
        self.assertIsNone(page["next_page_token"])

    def test_list_same_repo_identity_not_split(self):  # Req: F372
        self.repos.set_dormant("pr-root", "root", "/repos/x/./y", True,
                               expected_version=0, operation_id="op-1")
        self._put_task(1, "/repos/x/y/", "running")  # 变体形同仓
        page = self.repos.list()
        self.assertEqual([r["path"] for r in page["items"]],
                         ["/repos/x/y"])  # 归一单射不裂行
        row = page["items"][0]
        self.assertEqual((row["dormant"], row["active_tasks"]), (True, 1))
        self.assertIsNotNone(self.repos.get("/repos/x/y"))  # 同身份 get

    def test_list_worktree_not_inherit_dormant(self):  # Req: F372
        self.repos.set_dormant("pr-root", "root", "/repos/main", True,
                               expected_version=0, operation_id="op-1")
        self._put_task(1, "/repos/main__wt-x", "running")
        self._put_task(2, "/repos/main/sub", "running")
        rows = {r["path"]: r for r in self.repos.list()["items"]}
        self.assertEqual(rows["/repos/main"]["dormant"], True)
        self.assertEqual(rows["/repos/main__wt-x"]["dormant"], False)
        self.assertEqual(rows["/repos/main/sub"]["dormant"], False)
        self.assertEqual(rows["/repos/main"]["active_tasks"], 0)  # 精确匹配

    def test_list_poison_task_row_skipped_not_fatal(self):  # Req: F372
        # 评审 B-1：task 写闸仅 isabs——毒形 project_dir 跳行不毒列表
        self._put_task(1, "/repos/ok", "running")
        self._put_task(2, "/tmp/\x01x", "running")  # 控制字符毒形
        page = self.repos.list()
        self.assertEqual([r["path"] for r in page["items"]],
                         ["/repos/ok"])
        self.assertEqual(page["items"][0]["active_tasks"], 1)  # 毒形不计

    def test_list_zero_write(self):  # Req: F372 — 内部读零写
        self._put_row()
        self._put_task(1, "/repos/main", "running")
        obs = harness.GitJournalObserver(self.home.state)
        head, n_tx = obs.head(), len(obs.txs())
        self.repos.list()
        self.assertEqual((obs.head(), len(obs.txs())), (head, n_tx))

    def test_list_pagination_and_limit(self):  # Req: F372
        for p in ("/repos/c", "/repos/a", "/repos/b"):
            self._put_row(p)
        page1 = self.repos.list(limit=2)
        self.assertEqual([r["path"] for r in page1["items"]],
                         ["/repos/a", "/repos/b"])
        self.assertEqual(page1["next_page_token"], "/repos/b")  # path 非 id
        page2 = self.repos.list(page_token=page1["next_page_token"],
                                limit=2)
        self.assertEqual([r["path"] for r in page2["items"]],
                         ["/repos/c"])
        self.assertIsNone(page2["next_page_token"])
        self.assertEqual([r["path"] for r in
                          self.repos.list(limit=50)["items"]],
                         ["/repos/a", "/repos/b", "/repos/c"])
        for limit in (0, 51, True, "20", None, 2.0):
            with self.subTest(limit=limit):
                self._code(lambda l=limit: self.repos.list(limit=l),
                           "invalid_argument")
        for tok in ("", 5, True):
            with self.subTest(tok=tok):
                self._code(lambda t=tok: self.repos.list(page_token=t),
                           "invalid_argument")

    # ---- 生产接线边界 ----

    def test_service_surface_exact_no_production_wiring(self):  # Req: F372
        self.assertEqual(
            sorted(n for n in vars(RepoService) if not n.startswith("_")),
            ["get", "list", "set_dormant"])
        import agorad.transport.http_v4 as t4
        from agorad.api import catalog
        specs = []

        def _collect(v):
            if isinstance(v, catalog.ActionSpec):
                specs.append(v)
            elif isinstance(v, (list, tuple)):
                for x in v:
                    _collect(x)

        for name in dir(t4):  # 传输面全部 ActionSpec（F378 起 repo 三动作
            # 入 P3OpsHttpV4 目录；内部维护面仍不入 catalog）
            _collect(getattr(t4, name))
        self.assertTrue(specs)  # 传输面动作表在案
        names = {s.resource + "." + s.action for s in specs}
        for exposed in ("repo.get", "repo.list", "repo.set_dormant"):
            self.assertIn(exposed, names, exposed)  # F378 公开三动作在面

    def test_not_registered_in_inits(self):  # Req: F372
        self.assertNotIn("RepoState", vars(agorad.model))
        self.assertNotIn("normalize", vars(agorad.model))
        self.assertNotIn("RepoService", vars(agorad.application))
        self.assertNotIn("repo_to_data", vars(agorad.application))


if __name__ == "__main__":
    unittest.main()
