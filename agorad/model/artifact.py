"""agorad.model.artifact — 纯 Artifact 域模型＋art id 单源（Req: F373）。

零 I/O，依赖仅 stdlib＋agorad.api；只读投影面（无 state/version——不可
变落点，剪枝归 retention，变更归重录）。id 与注册目录 relative_run_dir
<task_id>/<ts>-<phase>-<seq> 摘要绑定：art-<sha256(relative_run_dir)
[:16]>——读身份只有派生 id，绝不接受 relative_path/task_id/目录名。
规则全录 docs/reqs/entries/F373.md。
"""
import hashlib
import re
from dataclasses import dataclass

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


ARTIFACT_TYPE = "artifact"
ARTIFACT_ID_RE = re.compile(r"art-[0-9a-f]{16}\Z")


def artifact_id(relative_run_dir: str) -> str:
    """relative run dir → art-<sha256(...)[:16]>（id 派生单源）。"""
    digest = hashlib.sha256(relative_run_dir.encode("utf-8")).hexdigest()
    return "art-" + digest[:16]


@dataclass(frozen=True)
class Artifact:
    """gate artifact 只读投影：DiskArtifactSink 落盘 run 的纯数据形。"""

    id: str
    type: str
    task_id: str
    phase: str
    result: str
    relative_path: str
    bytes: int
    metadata: dict
    created_at_ms: int

    def __post_init__(self):
        if self.type != ARTIFACT_TYPE:
            raise _invalid(f"type 恒 '{ARTIFACT_TYPE}'")
        if not isinstance(self.id, str) \
                or not ARTIFACT_ID_RE.fullmatch(self.id):
            raise _invalid("id 须形如 art-<16hex>")
        rp = self.relative_path
        if not isinstance(rp, str) or rp.count("/") != 1 \
                or not all(rp.split("/")):
            raise _invalid(f"relative_path 须 <task_id>/<run> 两段: {rp!r}")
        if self.id != artifact_id(rp):  # 摘要绑定：id 与路径不可各自漂移
            raise _invalid("id 须 art-<sha256(relative_path)[:16]>")
        for name in ("task_id", "phase", "result"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise _invalid(f"{name} 须非空 str")
        if type(self.bytes) is not int or self.bytes < 0:
            raise _invalid("bytes 须非负 int（bool 拒）")
        if not isinstance(self.metadata, dict):
            raise _invalid("metadata 须 dict")
        if type(self.created_at_ms) is not int:
            raise _invalid("created_at_ms 须 int 毫秒时间戳（bool 拒）")
