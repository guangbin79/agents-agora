"""agorad.model.repo — 纯 RepoState 域模型＋canonical path 单源（Req: F372）。

零 I/O，依赖仅 stdlib＋agorad.api；version 0＝待 store 分配。normalize
是路径与 ID 单源：id 派生（repo_id）、存储 path、RepoService 入参归一与
任务 project_dir 并集聚合共用本函数；本模块只定义词汇表与不变式，服务
（RepoService）归 application 层。禁 realpath——零 I/O，symlink 不翻
身份：canonical 只做 os.path.normpath 词法折叠（worktree 与主仓各自
独立身份，不做前缀/父路径推导）。
"""
import hashlib
import os
import re
from dataclasses import dataclass

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


REPO_TYPE = "repo"
_RE_REPO_ID = re.compile(r"rp-[0-9a-f]{16}\Z")
_CTRL = frozenset(chr(c) for c in range(0x20)) | {chr(0x7f)} \
    | {chr(c) for c in range(0x80, 0xA0)}  # C0＋DEL＋C1（Unicode Cc 全域）


def normalize(path) -> str:
    """path → canonical 仓库路径（单一纯函数，零 I/O）。

    拒非 str/空串/孤代理/控制字符/非绝对路径；os.path.normpath 词法
    折叠（./、//、尾 /、.. 段；POSIX normpath 恰保留双斜杠开头——
    //x 折一为 /x，同仓不裂身份）。禁 realpath——symlink 不翻身份，
    canonical path 即身份（get/list/set_dormant 入参与任务 project_dir
    并集共用本函数）。
    """
    if not isinstance(path, str) or not path:
        raise _invalid(f"path 须非空 str: {path!r}")
    try:  # 孤代理（JSON 反序列化可产）拒——下游 sha256 encode 裸异常面
        path.encode("utf-8")
    except UnicodeEncodeError:
        raise _invalid("path 须可 UTF-8 编码") from None
    if any(c in _CTRL for c in path):
        raise _invalid("path 禁控制字符")
    if not os.path.isabs(path):
        raise _invalid(f"path 须绝对路径: {path!r}")
    canonical = os.path.normpath(path)
    if canonical.startswith("//"):  # POSIX normpath 恰保留双斜杠开头
        canonical = canonical[1:]  # （3+ 段已折）——折一同单源身份
    return canonical


def repo_id(canonical_path: str) -> str:
    """canonical path → rp-<sha256(path)[:16]>（id 派生单源）。"""
    digest = hashlib.sha256(canonical_path.encode("utf-8")).hexdigest()
    return "rp-" + digest[:16]


@dataclass(frozen=True)
class RepoState:
    """repo 注册资源：store 全版本持久化的纯数据形（version 0＝待
    store 分配）。path 须 canonical 绝对路径（normalize 同闸）；id 与
    path 摘要绑定；dormant 严格 bool；无 tombstone/delete 面。"""

    id: str
    type: str
    path: str
    dormant: bool
    version: int
    created_at_ms: int
    updated_at_ms: int

    def __post_init__(self):
        if self.type != REPO_TYPE:
            raise _invalid(f"type 恒 '{REPO_TYPE}'")
        if not isinstance(self.id, str) or not _RE_REPO_ID.fullmatch(self.id):
            raise _invalid("id 须形如 rp-<16hex>")
        canonical = normalize(self.path)  # path 须 canonical（单源同闸）
        if canonical != self.path:
            raise _invalid(f"path 须 canonical: {self.path!r}")
        if self.id != repo_id(canonical):
            raise _invalid("id 须 rp-<sha256(canonical path)[:16]>")
        if type(self.dormant) is not bool:
            raise _invalid("dormant 须严格 bool")
        if type(self.version) is not int or self.version < 0:
            raise _invalid("version 须非负 int（bool 拒；0＝待 store 分配）")
        for name in ("created_at_ms", "updated_at_ms"):
            if type(getattr(self, name)) is not int:
                raise _invalid(f"{name} 须 int 毫秒时间戳（bool 拒）")
