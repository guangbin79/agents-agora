"""Req: F380 — v4 daemon 部署入口真机测试。

真进程拉起 agorad/main.py（fixture 真真 Gitx 建 env worktree＋裸
store.uow() 播种 succeeded dispatch run＋build_env effect 记录＝dispatch
证据——task.dispatch 路由归 F382、IdentityService.bind_pointer 缝归
Task4/7，本单禁依赖真 dispatch HTTP）；stdout 恰 ready 一行零 token；
service.json 恰七键；root.json 恰五键＋credential.token 0600；HTTP 只走
catalog GET＋task.complete/get，OOB verify_only complete→closed 全链
（verify 真跑 env worktree、artifact 落 gate-artifacts）；SIGTERM 干净
停止零残留进程。
"""

import json
import os
import pathlib
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

from agorad.access.effect_runner import EFFECT_ACTION, EFFECT_PRINCIPAL
from agorad.access.gitx import Gitx
from agorad.gitstore import GitStore, OperationRecord

ROOT = pathlib.Path(__file__).resolve().parent.parent
NOW = 1_700_000_000_000
TID = "ag-deploy-1"
RUN_ID = "run-deploy-1"
READY = "agorad-v4 ready port="


def _git(*args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True,
                          capture_output=True, text=True)


def _seed(home, repo, env, base):
    """裸 store.uow() 播种：principal＋running 任务（OOB/verify_only/
    verify cmd=cat marker）＋succeeded dispatch run＋build_env effect
    记录（env/base 指真 worktree，解析位 <run_id>-start-1-1）。"""
    store = GitStore(str(home / "state"), clock=lambda: NOW)
    try:
        with store.uow():
            store.put_principal("pr-root-bootstrap", "root")
            store.put_principal("pr-worker-1", "worker")
            store.put_task_v4({
                "id": TID, "version": 0, "state": "running", "title": "t",
                "goal": "g", "owner_principal_id": "pr-root-bootstrap",
                "assignee_principal_id": "pr-worker-1",
                "project_dir": str(repo),
                "review_policy": {"mode": "verify_only", "policy_version": 1},
                "verify": {"cmd": "cat marker-in-env.txt"},
                "delivery": {"deliverable": "out_of_band"},
                "created_at_ms": NOW, "updated_at_ms": NOW, "after": []})
            store.put_workflow_run(
                {"id": RUN_ID, "name": "dispatch", "workflow_version": 1,
                 "version": 0, "state": "succeeded", "step": "start",
                 "attempt": 2, "task_id": TID, "created_at_ms": NOW,
                 "updated_at_ms": NOW})
            store.put_operation(OperationRecord(
                principal_id=EFFECT_PRINCIPAL, action=EFFECT_ACTION,
                operation_id=f"{RUN_ID}-start-1-1",
                payload=json.dumps(
                    {"payload": {"action": "build_env"},
                     "expected_version": None},
                    sort_keys=True, separators=(",", ":")),
                result={"params": {"project_dir": str(repo)},
                        "result": {"env": env, "base": base}},
                version=0, created_at_ms=NOW))
    finally:
        store.close()


def _boot(home, timeout=30.0):
    env = {k: v for k, v in os.environ.items()
           if k not in ("AGORA_PORT", "AGORA_OC_URL", "AGORA_OC_PASSWORD",
                        "AGORA_HOME")}
    env.update(AGORA_HOME=str(home), AGORA_OC_URL="http://127.0.0.1:9",
               AGORA_PORT="0", PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.Popen([sys.executable, str(ROOT / "agorad" / "main.py")],
                         cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True,
                         start_new_session=True)
    lines = []
    deadline = time.time() + timeout
    try:
        while time.time() < deadline and p.poll() is None:
            if not select.select([p.stdout], [], [], 0.5)[0]:
                continue
            line = p.stdout.readline()
            if not line:
                break
            lines.append(line.rstrip("\n"))
            if READY in lines[-1]:
                return p, lines
        raise AssertionError(f"未等到 ready 行：{lines}")
    except BaseException:
        _stop(p)
        raise


def _stop(p):
    if p.poll() is None:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        except OSError:
            p.terminate()
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            p.wait(timeout=5)
    if p.stdout:
        p.stdout.close()


def _call(port, method, path, body=None, *, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def _stray_under(fix):
    """fix 下残留进程扫描（cwd 落 fixture 内＝未净；自身除外）。"""
    strays = []
    for ent in pathlib.Path("/proc").iterdir():
        if not ent.name.isdigit() or ent.name == str(os.getpid()):
            continue
        try:
            cwd = os.readlink(ent / "cwd")
        except OSError:
            continue
        if cwd == str(fix) or cwd.startswith(str(fix) + os.sep):
            strays.append((ent.name, cwd))
    return strays


class TestV4DeployedEntrypoint(unittest.TestCase):
    def test_daemon_boot_verify_only_oob_closed_and_clean_stop(self):
        fix = pathlib.Path(tempfile.mkdtemp(prefix="agora-v4-ep-"))
        self.addCleanup(lambda: subprocess.run(
            ["chmod", "-R", "u+w", str(fix)], check=False,
            capture_output=True))
        self.addCleanup(lambda: _stray_kill(fix))
        self.addCleanup(shutil.rmtree, fix, True)
        home, repo = fix / "home", fix / "repo"
        repo.mkdir()
        _git("init", "-q", "-b", "main", cwd=repo)
        _git("-c", "user.email=t@t", "-c", "user.name=t", "commit",
             "--allow-empty", "-q", "-m", "init", cwd=repo)
        env = Gitx().build_env(str(repo), TID)
        (pathlib.Path(env) / "marker-in-env.txt").write_text("ok\n")
        base = _git("rev-parse", "HEAD", cwd=env).stdout.strip()
        _seed(home, repo, env, base)

        p, lines = _boot(home)
        try:
            # stdout 恰 ready 一行，零 token 明文（禁平移 v3 牌行）
            self.assertEqual(len(lines), 1, lines)
            self.assertNotIn("token", lines[0].lower())
            port = int(lines[0].split("port=")[1].split()[0])
            self.assertEqual(lines[0].split()[-1], "api=4")
            # service.json 恰七键
            sj = json.loads((home / ".agora" / "service.json").read_text())
            self.assertEqual(
                set(sj), {"backend", "api_version", "url", "port", "pid",
                          "version", "started_at_ms"})
            self.assertEqual((sj["backend"], sj["api_version"], sj["port"]),
                             ("v4", 4, port))
            for stale in ("started", "oc_version", "storage_version"):
                self.assertNotIn(stale, sj)
            # root.json 恰五键＋引用既有 0600 credential.token（零 token 明文）
            root_path = home / ".agora" / "root.json"
            self.assertEqual(
                stat.S_IMODE(os.stat(root_path).st_mode), 0o600)
            root = json.loads(root_path.read_text())
            self.assertEqual(
                set(root), {"version", "principal_id", "session_id", "role",
                            "token_file"})
            self.assertEqual((root["version"], root["principal_id"],
                              root["session_id"], root["role"]),
                             (1, "pr-root-bootstrap", None, "root"))
            token_path = home / root["token_file"]
            self.assertEqual(
                stat.S_IMODE(os.stat(token_path).st_mode), 0o600)
            token = token_path.read_text(encoding="utf-8").strip()
            self.assertTrue(token)
            # HTTP catalog GET（公开零鉴权）
            st, doc = _call(port, "GET", "/api/v4/catalog")
            self.assertEqual((st, doc["api_version"]), (200, 4))
            # task.get：播种任务在案（真实 worktree＋dispatch 证据）
            st, env_doc = _call(port, "POST", "/api/v4/task/get",
                                {"request_id": "rq-g",
                                 "params": {"task_id": TID}}, token=token)
            self.assertEqual(st, 200, env_doc)
            self.assertEqual(env_doc["result"]["state"], "running")
            # OOB verify_only complete→closed 全链（verify 真跑 env）
            st, done = _call(port, "POST", "/api/v4/task/complete",
                             {"request_id": "rq-c", "operation_id": "op-dep",
                              "params": {"task_id": TID,
                                         "expected_version": 1,
                                         "result": {
                                             "kind": "out_of_band",
                                             "reference": "ticket-42"}}},
                             token=token)
            self.assertEqual(st, 200, done)
            self.assertEqual(done["result"]["task"]["state"], "closed")
            self.assertEqual(done["result"]["outcome"]["outcome"],
                             "delivered")
            st, after = _call(port, "POST", "/api/v4/task/get",
                              {"request_id": "rq-g2",
                               "params": {"task_id": TID}}, token=token)
            self.assertEqual(after["result"]["state"], "closed")
            # verify 真跑 env worktree：artifact 落 gate-artifacts 携 effect_id
            art_root = home / "state" / "gate-artifacts" / TID
            metas = sorted(art_root.rglob("meta.json"))
            self.assertEqual(len(metas), 2)  # verify_env＋verify_integration
            metas_data = [json.loads(m.read_text()) for m in metas]
            self.assertEqual(sorted(m["phase"] for m in metas_data),
                             ["verify_env", "verify_integration"])
            completion_run = done["result"]["run"]["id"]
            extras = [m["extra"]["effect_id"] for m in metas_data]
            self.assertEqual(
                sorted(extras),
                sorted((f"{completion_run}-start-1-0",
                        f"{completion_run}-integration-3-0")))
        finally:
            _stop(p)
        # SIGTERM 干净停止：退出码＋零残留进程＋端口关闭
        self.assertIsNotNone(p.poll())
        strays = _stray_under(fix)
        self.assertEqual(strays, [])
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=2).close()


def _stray_kill(fix):
    """兜底清扫：addCleanup 阶段仍存活于 fixture 下的进程组 SIGKILL。"""
    for pid, _cwd in _stray_under(fix):
        try:
            os.kill(int(pid), signal.SIGKILL)
        except OSError:
            pass


if __name__ == "__main__":
    unittest.main()
