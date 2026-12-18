"""Req: F428 — /cred_for_sid env_dir 原生形态（R1）。

a. dsh/pi 任务 env_dir 回宿主 env 目录（ex-F184/F191 的 /work/task-env
   容器挂载位钉死随 docker 面退役）；oc 任务行为不变。
b. shim 写闸 cwd 比对成立：回流 env_dir 与 worker 会话 cwd 同源——
   dsh 会话 cwd＝create 的 initialize{cwd}＝行 env_dir 原样（适配器
   测试锚）、pi 会话 cwd＝spawn cwd＝env_dir（适配器测试锚）；本文件
   锚行 env_dir 原样回流，两侧拼合即 shim 判定链的字串等值域。
HTTP 面用真实服务夹具 test_v3_server._Base；行经 storage 直seed（不触
真 worker create）。
"""
import json
import os
import unittest

from agorad.domain import Credential, Task, VerifySpec
from tests.test_v3_server import _Base

ENV = "/plaza/repo__wt-ag-x/env-x"  # 宿主 env 目录形态（任意绝对路径）


class TestCredEnvDirNative(_Base):
    def _seed(self, tid, harness, sid):
        row = dict(id=tid, state="dispatched", title=tid, goal="g",
                   project_dir="/repo", target_branch="v3-runtime",
                   dispatcher_sid="ses-dsp", root_sid="ses-dsp",
                   chain_depth=1, created_ms=1, updated_ms=1,
                   harness=harness, env_dir=ENV, worker_sid=sid,
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by="ses-dsp",
                                     registered_at_ms=1))
        creds = self.home.path / "credentials"
        creds.mkdir(parents=True, exist_ok=True)
        tok = f"tok-{sid}"
        p = creds / f"{sid}.token"  # secret 先落盘后记账（F151 签发铁则）
        p.write_text(json.dumps({"token": tok}) + "\n", encoding="utf-8")
        os.chmod(p, 0o600)
        with self.stack.storage.uow():
            self.stack.storage.upsert_task(Task(**row))
            self.stack.storage.put_credential(Credential(
                sid=sid, token=tok, task_id=None, created_ms=1))

    def test_dsh_pi_env_dir_is_host_path(self):  # Req: F428 f
        for tid, harness, sid in (("ag-f428a", "dsh", "session-native1"),
                                  ("ag-f428b", "pi", "01nativepi2")):
            self._seed(tid, harness, sid)
            s, b = self.call("cred_for_sid", {"sid": sid})
            self.assertEqual(s, 200, b)
            self.assertEqual(b["env_dir"], ENV)  # 宿主 env 目录原样回流
            self.assertEqual(b["tid"], tid)

    def test_opencode_env_dir_unchanged(self):
        self._seed("ag-f428c", "opencode", "ses-oc-native")
        s, b = self.call("cred_for_sid", {"sid": "ses-oc-native"})
        self.assertEqual((s, b["env_dir"]), (200, ENV))


if __name__ == "__main__":
    unittest.main()
