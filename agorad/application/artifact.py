"""agorad.application.artifact — v4 ArtifactService（Req: F373，P3-8）。

受 scope 约束的 gate artifact 只读服务：get/list 扫 root 重派生 art id
匹配（唯一读面＝格式校验的 art-16hex，绝不收路径/目录名）；scope 经
TaskService.visible_task_ids 单源（root None＝全量哨兵），不复制闭包。
脱敏双层：metadata 复用 task_projection.redact 递归键删除；tail 值级
scrub 仅赋值形态（token|secret|credential|password|api[_-]?key 后接
=/:）值→[redacted]——禁全文高熵替换（git sha 不误杀），root 视图同款。
路径安全：跳过 symlink 任务/run 目录；meta.json/output.log 经
O_NOFOLLOW＋O_NONBLOCK＋fstat 常规文件闸打开（TOCTOU 收口，同
credential_files 口径）；meta.json 另设读前体积闸 _META_MAX_BYTES=1MiB
（st_size 超限零读记账 anomaly——Req: F378，get/list 同闸 tail 不受
影响）；run dir realpath 须位于 root 内；除 meta.json/
output.log 外零文件读取。anomalies 独立不混 items 不阻断（root OSError
吞为 anomaly；scope 过滤——foreign tid/root 级细节不对受限调用方回传）。
list 先过滤再分页，(task_id,relative_run_dir) 升序 keyset（token=末行
relative_run_dir，比较对齐排序二元组——tid 含 '-' 时纯串序与二元组序
不一致）。result 词表：meta rc==0→ok，否则 failure_kind 或 failed。
retention＝DiskArtifactSink 单源复用 F291；get/list 零剪枝，无 delete。
不接生产，零新依赖，不新增 GitStore 族。规则全录
docs/reqs/entries/F373.md。
"""
import dataclasses
import json
import os
import pathlib
import re
import stat
import sys
import time

from agorad.api import ApiError
from agorad.application.task_projection import redact
from agorad.gateverify import DiskArtifactSink
from agorad.model import Role
from agorad.model.artifact import (
    ARTIFACT_ID_RE,
    ARTIFACT_TYPE,
    Artifact,
    artifact_id,
)

__all__ = ["ArtifactService"]

_TAIL_DEFAULT = 65536
_TAIL_MAX = 1048576
_META_MAX_BYTES = 1048576  # Req: F378 meta.json 读前体积闸（st_size 零读）
_LIMIT_MAX = 50
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)  # 同 credential_files 口径
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)

# Req: F373 值级 scrub：(?<![A-Za-z0-9]) 放行 SNAKE_CASE 前缀、挡大词内
# 误杀（mytoken=）；值取 \S+ 到空白为止
_SCRUB_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])((?:api[_-]?key|credential|password|secret|token)"
    r"\s*[=:]\s*)\S+")


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


def _within_root(root_real, real):
    """run dir realpath 须位于 root realpath 内（相等亦拒——run 非 root）；
    用 parents 不用 startswith（/srv/root2 非法冒充 /srv/root 前缀）。"""
    return real != root_real and root_real in real.parents


class ArtifactService:
    """gate artifact 只读入口：get/list/maintain_retention。"""

    def __init__(self, root, tasks, keep=50, clock=None):
        """tasks＝TaskService 注入（scope 复用 visible_task_ids 单源）；
        keep 透传 DiskArtifactSink（无效值 ValueError 在 maintain 时直
        通）；clock＝meta 缺 ended_at_ms 时点回退。"""
        self._root = pathlib.Path(root)
        self._root_real = self._root.resolve()
        self._tasks = tasks
        self._keep = keep
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- 共用小闸（同 task/timer 服务款）----

    @staticmethod
    def _role(role):
        if isinstance(role, Role):
            return role
        try:
            return Role(role)
        except ValueError:
            raise _invalid(f"未知 role: {role!r}") from None

    @staticmethod
    def _seg(actor, name="actor"):
        if not isinstance(actor, str) or not actor:
            raise _invalid(f"{name} 须非空 str")
        return actor

    @staticmethod
    def _tail_bytes(tail_bytes):
        if type(tail_bytes) is not int or not 0 <= tail_bytes <= _TAIL_MAX:
            raise _invalid(f"tail_bytes 须 int 0..{_TAIL_MAX}（bool 拒）")
        return tail_bytes

    @staticmethod
    def _scrub(text):
        return _SCRUB_RE.sub(r"\1[redacted]", text)

    @staticmethod
    def _result_of(meta):
        """result 词表：meta rc==0→ok，否则 failure_kind 或 failed。"""
        rc = meta.get("rc")
        if type(rc) is int and rc == 0:
            return "ok"
        fk = meta.get("failure_kind")
        return fk if isinstance(fk, str) and fk else "failed"

    # ---- 扫描与读取（除 meta.json/output.log 外零文件读取）----

    def _scan_runs(self):
        """扫 root 全部注册 run 目录（名单源 _is_run 禁抄正则）：跳过
        并记账 symlink/非注册名/越界/OSError——返回 ([(tid, run, real)],
        [(tid|None, anomaly)])，tid=None＝root 级仅 root 视图回传。"""
        anomalies = []
        try:
            tentries = sorted(self._root.iterdir())
        except OSError as exc:
            return [], [(None, f"artifact root 不可扫描: {exc}")]
        runs = []
        for tentry in tentries:
            if tentry.is_symlink():
                anomalies.append(
                    (tentry.name, f"symlink 任务目录跳过: {tentry.name}"))
                continue
            if not tentry.is_dir():
                continue  # root 散文件非任务目录，不入扫描不入账
            try:
                rentries = sorted(tentry.iterdir())
            except OSError as exc:
                anomalies.append(
                    (tentry.name, f"任务目录不可扫描 {tentry.name}: {exc}"))
                continue
            for rentry in rentries:
                rel = f"{tentry.name}/{rentry.name}"
                if not DiskArtifactSink._is_run(rentry.name):
                    anomalies.append(
                        (tentry.name, f"非 <ts>-<phase>-<seq> 目录名: {rel}"))
                    continue
                if rentry.is_symlink():
                    anomalies.append(
                        (tentry.name, f"symlink run 目录拒读: {rel}"))
                    continue
                try:
                    real = rentry.resolve(strict=True)
                except OSError as exc:
                    anomalies.append(
                        (tentry.name, f"run 目录不可解析 {rel}: {exc}"))
                    continue
                if not _within_root(self._root_real, real):
                    anomalies.append(
                        (tentry.name, f"run 目录 realpath 越 root 界: {rel}"))
                    continue
                runs.append((tentry.name, rentry.name, real))
        return runs, anomalies

    @staticmethod
    def _read_meta(real_run_dir, rel):
        """读 meta.json：O_NOFOLLOW＋O_NONBLOCK 打开＋fstat 常规文件闸
        （同 credential_files._read_regular 口径——lstat→open TOCTOU 收
        口，symlink ELOOP 归 anomaly 面）；缺失/不可解析/非 JSON object
        → (None, anomaly)。"""
        meta_path = real_run_dir / "meta.json"
        try:
            fd = os.open(meta_path, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode):
                    return None, f"meta.json 非常规文件拒读: {rel}"
                if st.st_size > _META_MAX_BYTES:  # Req: F378 超 1MiB 零读
                    return None, (f"meta.json 超 {_META_MAX_BYTES} 字节拒读"
                                  f"（get/list 同闸）: {rel}")
                meta = json.loads(f.read())
        except OSError as exc:
            return None, f"meta.json 不可读 {rel}: {exc}"
        except ValueError as exc:
            return None, f"meta.json 不可解析 {rel}: {exc}"
        except (RecursionError, MemoryError):  # 评审 R2 B-F1：深嵌套/超大
            return None, f"meta.json 嵌套过深拒读: {rel}"
        if not isinstance(meta, dict):
            return None, f"meta.json 须 JSON object: {rel}"
        return meta, None

    @staticmethod
    def _read_tail(real_run_dir, rel, tail_bytes):
        """output.log 尾部只读：O_NOFOLLOW＋fstat 常规文件闸（同 meta 闸
        ——非常规文件/设备拒读，评审 R2 C-F1）；seek(-min(tail, size))；
        OSError → ("", anomaly) 降级不炸面。"""
        log_path = real_run_dir / "output.log"
        try:
            fd = os.open(log_path, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode):
                    return "", f"output.log 非常规文件拒读: {rel}"
                n = min(tail_bytes, st.st_size)
                if n:
                    f.seek(-n, os.SEEK_END)
                data = f.read()
        except OSError as exc:
            return "", f"output.log 不可读 {rel}: {exc}"
        return data.decode("utf-8", errors="replace"), None

    def _load(self, tid, run_name, real, tail_bytes):
        """run → (Artifact|None, tail, anomaly)：phase/bytes 坏形→
        anomaly；ended_at_ms 缺→回本钟；tail 拒读降级空串留痕 stderr。"""
        rel = f"{tid}/{run_name}"
        meta, err = self._read_meta(real, rel)
        if meta is None:
            return None, "", err
        phase = meta.get("phase")
        size = meta.get("bytes")
        if not isinstance(phase, str) or not phase \
                or type(size) is not int or size < 0:
            return None, "", f"meta 字段不可用（phase/bytes）: {rel}"
        tail = ""
        if tail_bytes:  # 0＝仅 metadata，output.log 零触碰
            tail, terr = self._read_tail(real, rel, tail_bytes)
            if terr:
                print(f"agorad-v4 artifact tail anomaly {terr}",
                      file=sys.stderr, flush=True)
        created = meta.get("ended_at_ms")
        if type(created) is not int:
            created = self._clock()
        try:
            art = Artifact(id=artifact_id(rel), type=ARTIFACT_TYPE,
                           task_id=tid, phase=phase,
                           result=self._result_of(meta), relative_path=rel,
                           bytes=size, metadata=redact(meta),
                           created_at_ms=created)
        except RecursionError:  # 评审 R2：redact 深嵌套崩层归 anomaly 面
            return None, "", f"meta 嵌套过深不可投影: {rel}"
        return art, tail, None

    # ---- 读取（Req: F373 get/list 与 scope 三级）----

    def get(self, actor, role, artifact_id_param, tail_bytes=_TAIL_DEFAULT):
        """仅收格式校验 art-16hex（路径/目录名/tid 一律 invalid_argument）；
        未知 id/foreign/meta 损形均同形 null（timer 同形）。九键＋tail。"""
        actor = self._seg(actor)
        role = self._role(role)
        if not isinstance(artifact_id_param, str) \
                or not ARTIFACT_ID_RE.fullmatch(artifact_id_param):
            raise _invalid("artifact_id 须形如 art-<16hex>（不接受路径/"
                           "目录名）")
        tail_bytes = self._tail_bytes(tail_bytes)
        vis = self._tasks.visible_task_ids(actor, role)
        runs, _ = self._scan_runs()
        for tid, run_name, real in runs:
            rel = f"{tid}/{run_name}"
            if artifact_id(rel) != artifact_id_param:
                continue
            if vis is not None and tid not in vis:
                return None  # foreign 同形 null
            art, tail, _ = self._load(tid, run_name, real, tail_bytes)
            if art is None:
                return None  # 损形注册目录无可投影——同形 null
            try:
                out = dataclasses.asdict(art)
            except RecursionError:  # 评审 R2 B-F2：asdict 独立崩层——同形 null
                return None
            out["tail"] = self._scrub(tail)
            return out
        return None

    def list(self, actor, role, task_id=None, phase=None, result=None,
             page_token=None, limit=20):
        """scope/task/phase/result 过滤→(task_id,relative_run_dir) 升序→
        keyset 分页（token=末行 relative_run_dir，比较按排序二元组严格 >
        回放稳定）；items 九键投影（零 log 读取）；anomalies 独立。"""
        actor = self._seg(actor)
        role = self._role(role)
        for name, val in (("task_id", task_id), ("phase", phase),
                          ("result", result)):
            if val is not None and (not isinstance(val, str) or not val):
                raise _invalid(f"{name} 须非空 str 或缺省")
        if type(limit) is not int or not 1 <= limit <= _LIMIT_MAX:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        if page_token is not None and (not isinstance(page_token, str)
                                       or not page_token):
            raise _invalid("page_token 须非空 str（末行 relative_run_dir）")
        vis = self._tasks.visible_task_ids(actor, role)
        runs, tagged = self._scan_runs()
        # 评审环 R1：扫描期 anomaly 按 scope 过滤——foreign tid/root 级
        # 细节不得对受限调用方回传（root 全量哨兵除外）
        anomalies = [msg for t, msg in tagged
                     if vis is None or (t is not None and t in vis)]
        rows = []
        for tid, run_name, real in runs:
            if vis is not None and tid not in vis:
                continue  # foreign 跳过
            if task_id is not None and tid != task_id:
                continue
            art, _, err = self._load(tid, run_name, real, 0)  # list 零 log 读
            if err:
                anomalies.append(err)
                continue
            if phase is not None and art.phase != phase:
                continue
            if result is not None and art.result != result:
                continue
            rows.append((tid, run_name, art))
        rows.sort(key=lambda r: (r[0], r[1]))
        if page_token is not None:
            token_task, _, token_run = page_token.partition("/")
            # 比较对齐排序二元组 (task_id, run)：tid 含 '-' 时 rel 纯串序
            # 与二元组序不一致，逐字段比较杜绝跨任务漏项/回放
            rows = [r for r in rows if (r[0], r[1]) > (token_task, token_run)]
        page = rows[:limit]
        items = []
        for tid, run_name, a in page:
            try:  # 评审 R2 B-F2：asdict 独立崩层——按行记账不炸面
                items.append(dataclasses.asdict(a))
            except RecursionError:
                anomalies.append(
                    f"meta 嵌套过深不可投影: {tid}/{run_name}")
        return {"items": items,
                "next_page_token": (f"{page[-1][0]}/{page[-1][1]}"
                                    if len(rows) > limit else None),
                "anomalies": anomalies}

    # ---- retention（Req: F291 单源复用）----

    def maintain_retention(self):
        """DiskArtifactSink(self._root, keep=self._keep) 构造期存量收敛＋
        latest keep 剪枝；keep<=0 ValueError 直通（sink 构造闸）。"""
        DiskArtifactSink(self._root, keep=self._keep)
