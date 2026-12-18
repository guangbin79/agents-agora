"""Req: F429 — verify 命令卫生闸 v4 传输测试。

create 与 update（verify.cmd 标量与 verify 整键两形）登记面拒脏命令：
ABSOLUTE_CD（绝对 cd/pushd）与 PROJECT_PATH（主仓绝对路径，含 ~/$HOME
展开）；相对 cd 与外部工具链绝对路径放行；拒绝零副作用（任务不落账/
版本不变），报因含 code/fragment/hint。夹具复用 test_task_transport
合流 app（TaskHttpV4，真实 HTTP 传输）。
"""
import os
import pathlib
import unittest
from unittest import mock

from tests.v4.test_task_transport import _Base as _TaskBase

_REL_CD = "cd agora-plugin && bun test"  # 相对 cd：放行范本（goal 逐字）
_TOOLCHAIN = "/usr/bin/python3 -m pytest"  # 主仓外工具链：放行范本


class TestVerifyHygieneGate(_TaskBase):
    def _project(self):
        return str(self.home.path)

    def _create(self, cmd, op):
        tok, sid = self._cred("dispatcher")
        params = {"goal": f"g-{op}", "title": f"t-{op}",
                  "execution": {"model": "prov/m",
                                "project_dir": self._project(),
                                "harness": "opencode"},
                  "verify": {"cmd": cmd},
                  "delivery": {"deliverable": "managed"}}
        return self._action("task", "create", params, token=tok,
                            session=sid, operation_id=op)

    def _mk_ok(self, op="op-hy0"):
        st, env = self._create("true", op)
        self.assertEqual((st, env["ok"]), (200, True), env)
        return env["result"]

    def _n_tasks(self):
        tok, sid = self._cred("dispatcher")
        st, env = self._action("task", "list", {}, token=tok, session=sid)
        self.assertEqual(st, 200, env)
        return len(env["result"]["items"])

    def _assert_reject(self, st, env, code):
        self.assertEqual(st, 400, env)
        self.assertEqual(env["error"]["code"], "invalid_argument", env)
        msg = env["error"]["message"]
        for key in (f"code={code}", "fragment=", "hint="):
            self.assertIn(key, msg, msg)

    def test_create_reject_absolute_cd(self):  # Req: F429
        n = self._n_tasks()
        self._assert_reject(*self._create("cd /tmp && pytest", "op-hy1"),
                            "ABSOLUTE_CD")
        self._assert_reject(*self._create("pushd /var && pytest", "op-hy2"),
                            "ABSOLUTE_CD")
        self.assertEqual(self._n_tasks(), n)  # 拒绝零副作用：任务不落账

    def test_create_reject_project_path(self):  # Req: F429
        proj = self._project()
        self._assert_reject(*self._create(f"grep -q x {proj}/sub/f", "op-hy3"),
                            "PROJECT_PATH")
        with mock.patch.dict(os.environ, {"HOME": proj}):
            self._assert_reject(
                *self._create("~/scripts/setup.sh", "op-hy4"), "PROJECT_PATH")
            self._assert_reject(
                *self._create("ls $HOME/notes && true", "op-hy5"),
                "PROJECT_PATH")

    def test_create_allow_relative_cd_and_toolchain(self):  # Req: F429
        for op, cmd in (("op-hy6", _REL_CD), ("op-hy7", _TOOLCHAIN)):
            st, env = self._create(cmd, op)
            self.assertEqual((st, env["ok"]), (200, True), env)
            self.assertEqual(env["result"]["verify"]["cmd"], cmd)

    def test_create_reject_absolute_cd_obfuscated(self):  # 终闸 R1 修复回归
        proj = self._project()
        with mock.patch.dict(os.environ, {"HOME": proj}):
            for op, cmd in (
                    ("op-hyb", "true\ncd /tmp && pytest"),  # 换行分隔
                    ("op-hyc", "ENV=a cd /tmp && pytest"),  # 赋值前缀
                    ("op-hyd", "cd $HOME/x && pytest"),  # cd 操作数 $HOME
                    ("op-hye", "cd ~ && pytest")):  # cd 操作数 ~（exact）
                self._assert_reject(*self._create(cmd, op), "ABSOLUTE_CD")

    def test_update_project_dir_alone_same_gate(self):  # 终闸 R2 修复回归
        t = self._mk_ok()
        other = self._project() + "-other"  # 夹具项目外的新 project_dir
        os.makedirs(other + "/sub", exist_ok=True)
        self.addCleanup(lambda: __import__("shutil").rmtree(
            other, ignore_errors=True))
        tok, sid = self._cred("dispatcher")
        # 布防：cmd 指向 other（对 P1 判放行）
        st, env = self._action(
            "task", "update",
            {"task_id": t["id"],
             "patch": {"verify.cmd": f"grep x {other}/sub/f"},
             "expected_version": t["version"]},
            token=tok, session=sid, operation_id="op-hyg")
        self.assertEqual((st, env["ok"]), (200, True), env)
        # 两步布防：单独换 project_dir 到 other → 拒（在案 cmd 指向其内）
        st, env = self._action(
            "task", "update",
            {"task_id": t["id"],
             "patch": {"execution": {"project_dir": other}},
             "expected_version": t["version"] + 1},
            token=tok, session=sid, operation_id="op-hyh")
        self._assert_reject(st, env, "PROJECT_PATH")
        # 拒绝零副作用：版本不变，project_dir 仍为夹具项目
        st, env = self._action("task", "get", {"task_id": t["id"]},
                               token=tok, session=sid)
        self.assertEqual(st, 200, env)
        got = env["result"]
        self.assertEqual(got["version"], t["version"] + 1)
        self.assertEqual(got["project_dir"], self._project())
        # 对照：cmd 不指新 project_dir 时，单独换 project_dir 放行
        st, env = self._action(
            "task", "update",
            {"task_id": t["id"], "patch": {"verify.cmd": "true"},
             "expected_version": t["version"] + 1},
            token=tok, session=sid, operation_id="op-hyi")
        self.assertEqual((st, env["ok"]), (200, True), env)
        st, env = self._action(
            "task", "update",
            {"task_id": t["id"],
             "patch": {"execution": {"project_dir": other}},
             "expected_version": t["version"] + 2},
            token=tok, session=sid, operation_id="op-hyj")
        self.assertEqual((st, env["ok"]), (200, True), env)

    def test_create_nul_byte_fail_open(self):  # 终闸 R2 修复回归
        st, env = self._create("grep x /tmp/\x00y", "op-hyk")
        self.assertEqual((st, env["ok"]), (200, True), env)  # 不 500、零拒

    def test_project_path_symlink_spelling(self):  # 终闸 R1 修复回归
        p = pathlib.Path(self._project())
        link = p.parent / (p.name + "-link")
        os.symlink(p, link)
        self.addCleanup(os.unlink, link)
        self._assert_reject(
            *self._create(f"grep -q x {link}/sub/f", "op-hyf"),
            "PROJECT_PATH")  # 分段 realpath 归一：经 symlink 拼写仍命中

    def test_update_verify_same_gate(self):  # Req: F429
        t = self._mk_ok()
        tok, sid = self._cred("dispatcher")
        # 标量 verify.cmd 同闸
        st, env = self._action(
            "task", "update",
            {"task_id": t["id"], "patch": {"verify.cmd": "cd /tmp"},
             "expected_version": t["version"]},
            token=tok, session=sid, operation_id="op-hy8")
        self._assert_reject(st, env, "ABSOLUTE_CD")
        # 整键 verify 同闸（~ 展开落主仓）
        with mock.patch.dict(os.environ, {"HOME": self._project()}):
            st, env = self._action(
                "task", "update",
                {"task_id": t["id"], "patch": {"verify": {"cmd": "~/x.sh"}},
                 "expected_version": t["version"]},
                token=tok, session=sid, operation_id="op-hy9")
        self._assert_reject(st, env, "PROJECT_PATH")
        # 拒绝零副作用：版本与命令原样
        st, env = self._action("task", "get", {"task_id": t["id"]},
                               token=tok, session=sid)
        self.assertEqual(st, 200, env)
        got = env["result"]
        self.assertEqual(got["version"], t["version"])
        self.assertEqual(got["verify"]["cmd"], "true")
        # 放行命令可正常登记
        st, env = self._action(
            "task", "update",
            {"task_id": t["id"], "patch": {"verify.cmd": _REL_CD},
             "expected_version": t["version"]},
            token=tok, session=sid, operation_id="op-hya")
        self.assertEqual((st, env["ok"]), (200, True), env)


if __name__ == "__main__":
    unittest.main()
