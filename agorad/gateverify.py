"""Req: F420 — P4B-14a v3 栈删除后的唯一驻留面：产物 sink＋契约错误族。

DiskArtifactSink 名字与位置不变（main.py 与 application/artifact.py
import 它）：F122 默认产物存储——$root/<tid>/<ts>-<phase>-<seq>/ 内
output.log＋meta.json；每任务保留最新 keep 个（F291 旋钮）；seq 单调防
同秒同 phase 撞名覆写，重启扫描续序。

ContractError 自 agorad/contracts.py 搬入（Req: F420——contracts.py 随
v3 栈删除；搬入时去掉依赖 v3 ERROR_TABLE 的 to_dict，v4 消费者按
code/message/details 属性判读）。

GateVerifyService 与其辅助函数（探针/分型/export 注入/看门狗 SpawnTracker/
车道面）随 v3 栈退役；门执行体 v4 语义归 access/completion_host 生产宿主
（verify 单）与 workflows。历史语义原文见 git 与 docs/reqs/entries
（F136/F206/F224 等）。
"""
import json
import os
import pathlib
import re
import shutil
import sys
import time

_TID_RE = re.compile(r"^[A-Za-z0-9_-]+$")  # 产物路径逃逸守卫


class ContractError(Exception):
    """契约校验失败（业务 code 携带）；message 含字段名，details 供机器判读。

    Req: F420 自 agorad/contracts.py 搬入（v3 错误表机器已删，to_dict
    不再随行）；字段面不变：code/message/details。当前生产代码零消费者
    （判别字面量钉住保留，供 v4 消费面接入）。
    """

    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details if details is not None else {}


class DiskArtifactSink:
    """F122 默认产物存储：$root/<tid>/<ts>-<phase>-<seq>/ 内 output.log＋
    meta.json；目录 0700/文件 0600 原子写；每任务保留最新 keep 个（Req:
    F291 AGORA_GATE_ARTIFACT_KEEP——落盘后按尾部 seq 剪枝＋构造时存量收敛；
    只认 <时间戳>-<phase>-<seq> 且 seq 为数字的自产目录，其余一律不碰）；
    seq 单调防同秒同 phase 撞名覆写，重启扫描续序。"""

    def __init__(self, root, keep=50):
        if keep <= 0:
            raise ValueError(f"keep 须为正整数（收到 {keep!r}）")
        self._root = pathlib.Path(root)
        self._keep = keep
        self._seq = self._max_seq()
        try:
            tdirs = [d for d in self._root.iterdir()
                     if not d.is_symlink() and d.is_dir()]
        except OSError:
            return
        for tdir in tdirs:  # Req: F291 存量任务启动即收敛
            self._prune(tdir)

    @staticmethod
    def _is_run(name):  # Req: F291 <时间戳>-<phase>-<seq> 且 seq 数字
        parts = name.rsplit("-", 2)
        return len(parts) == 3 and parts[-1].isdigit()

    def _prune(self, tdir):
        """Req: F291 任务目录剪枝：保留 seq 最大 keep 个；失败只留一行
        stderr（权限/竞态不回滚本次落盘，下轮 record 自愈重试）。"""
        try:
            runs = sorted((d for d in tdir.iterdir()
                           if not d.is_symlink() and d.is_dir()
                           and self._is_run(d.name)),
                          key=lambda d: int(d.name.rsplit("-", 1)[-1]))
        except OSError:
            return
        for d in runs[:max(len(runs) - self._keep, 0)]:
            try:
                shutil.rmtree(d)
            except OSError as e:
                print(f"agorad-v3 artifact prune failed on {d}: {e}",
                      file=sys.stderr, flush=True)

    def _max_seq(self):
        mx = 0
        try:
            for tdir in self._root.iterdir():
                if tdir.is_dir():
                    for d in tdir.iterdir():
                        s = d.name.rsplit("-", 1)[-1]
                        if d.is_dir() and s.isdigit():
                            mx = max(mx, int(s))
        except OSError:
            pass
        return mx

    def record(self, tid, phase, env_dir, cmd, rc, output, started_ms,
               ended_ms, *, error=None, extra=None, failure_kind=None):
        if not isinstance(tid, str) or not _TID_RE.match(tid):
            raise ValueError(f"tid 只允许 [A-Za-z0-9_-]+（收到 {tid!r}）")
        text = output if isinstance(output, str) else ""
        data = text.encode("utf-8", errors="replace")
        try:
            duration = round((ended_ms - started_ms) / 1000, 3)
        except TypeError:
            duration = None
        self._seq += 1
        d = self._root / tid / (
            time.strftime("%Y%m%dT%H%M%S",
                          time.localtime(ended_ms / 1000))
            + f"-{phase}-{self._seq:04d}")
        d.mkdir(parents=True, exist_ok=True)
        for p in (self._root, self._root / tid, d):
            os.chmod(p, 0o700)
        self._atomic(d / "output.log", data)
        meta = {"tid": tid, "phase": phase, "cmd": cmd, "cwd": env_dir,
                "rc": rc, "started_at_ms": started_ms,
                "ended_at_ms": ended_ms, "duration_s": duration,
                "bytes": len(data), "failure_kind": failure_kind,
                "error": str(error) if error is not None else None,
                "extra": extra, "path": str(d),
                "log": str(d / "output.log")}
        self._atomic(d / "meta.json",
                     json.dumps(meta, ensure_ascii=False, indent=1).encode())
        self._prune(self._root / tid)  # Req: F291 保留最新 keep 个
        return meta

    @staticmethod
    def _atomic(path, data):
        tmp = path.parent / (path.name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), 0o600)
        os.replace(tmp, path)
