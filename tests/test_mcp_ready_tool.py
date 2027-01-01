"""壳层本地 ready 工具契约（ag-6b3783cb）：T1-T5——round-trip／rc!=0 拒因外溢／
which 缺失指引／tools/list 广告／skill 挂接锚。驱动照 test_mcp_shell.py；stub 恰一行 JSON 照 test_agora_ready.py。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agora_mcp

ROOT = Path(__file__).resolve().parent.parent

_STUB = '''import json, os, sys
rc = int(os.environ.get("STUB_RC", "0"))
if rc == 0:
    print(json.dumps({"ready": [{"tid": "ag-ok1"}], "blocked": [{"tid": "ag-no1", "why": "ag-p1 running 未放行"}]}))
else:
    sys.stderr.write("看板不可达: stub 拒因（rc=%s）\\n" % rc)
sys.exit(rc)
'''


class ReadyToolTest(unittest.TestCase):
    """T1-T5：PATH monkeypatch 指向 stub agora 目录（非真 CLI，零联网）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stub = self.tmp / "agora"
        # shebang 钉 sys.executable——PATH 被 monkeypatch 后 /usr/bin/env 找不到 python3
        self.stub.write_text(f"#!{sys.executable}\n{_STUB}", encoding="utf-8")
        os.chmod(self.stub, 0o755)

    def call_ready(self, extra_env=None):
        env = {"PATH": str(self.tmp), **(extra_env or {})}
        with mock.patch.dict(os.environ, env):
            return agora_mcp.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                                     "params": {"name": "ready", "arguments": {}}})

    def test_t1_roundtrip_fixed_json(self):
        # T1 stub rc=0 固定 JSON → 返回体＝解析后 {"ready":…,"blocked":…}
        r = self.call_ready()
        self.assertEqual(r["id"], 9)
        self.assertEqual(json.loads(r["result"]["content"][0]["text"]),
                         {"ready": [{"tid": "ag-ok1"}], "blocked": [{"tid": "ag-no1", "why": "ag-p1 running 未放行"}]})

    def test_t2_nonzero_rc_stderr_tail(self):
        # T2 rc!=0 → 工具错误且正文带 stderr 尾部（拒因外溢）
        msg = self.call_ready({"STUB_RC": "2"})["error"]["message"]
        self.assertIn("rc=2", msg)
        self.assertIn("看板不可达", msg)

    def test_t3_missing_cli_guidance(self):
        # T3 PATH 无 agora 可执行 → 错误正文含指引（未见 agora CLI）
        empty = self.tmp / "empty"
        empty.mkdir()
        r = self.call_ready({"PATH": str(empty)})
        self.assertIn("error", r)
        self.assertIn("未见 agora CLI", r["error"]["message"])

    def test_t4_tools_list_advertises_ready(self):
        # T4 tools/list 含 name==ready 且 inputSchema 无必填参（服务端单源外追加）
        with mock.patch.object(agora_mcp, "_v3_tools", return_value=[]):
            tools = agora_mcp.handle(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        spec = next(t for t in tools if t["name"] == "ready")
        self.assertEqual(spec["inputSchema"]["required"], [])

    def test_t5_skill_hook_anchor(self):
        # T5 SKILL.md 挂接锚词（实际落稿："ready"＋"批量 task_dispatch"）
        text = (ROOT / "skills/agora-dispatch/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("ready", text)
        self.assertIn("批量 task_dispatch", text)


if __name__ == "__main__":
    unittest.main()
