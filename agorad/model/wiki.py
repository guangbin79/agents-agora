"""agorad.model.wiki — 纯 WikiPage 域模型＋路径归一单源（Req: F371）。

零 I/O，依赖仅 stdlib＋agorad.api；version 0＝待 store 分配。normalize
是路径与 ID 单源：id 派生（page_id）、存储 path、命名空间守卫（service
侧首段判定）共用本函数；本模块只定义词汇表与不变式，服务（WikiService）
归 application 层。symlink 检查不在本单——v4 wiki 是 Git 对象族，真实
文件导出的 symlink 防护留后续渲染任务（F371.md 明示边界）。
"""
import hashlib
import posixpath
import re
from dataclasses import dataclass

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


PAGE_TYPE = "wiki_page"
_RE_PAGE_ID = re.compile(r"wp-[0-9a-f]{16}\Z")
_RE_HASH = re.compile(r"[0-9a-f]{64}\Z")
_CTRL = frozenset(chr(c) for c in range(0x20)) | {chr(0x7f)} \
    | {chr(c) for c in range(0x80, 0xA0)}  # C0＋DEL＋C1（Unicode Cc 全域）


def normalize(path) -> str:
    """path → canonical wiki 页路径（单一纯函数）。

    拒空串/非 str、前导 /、wiki 首段（词法快径＋归一后同判）、穿越
    （.. 段）/空段（a//b、尾 /）/控制字符；点段折叠（./a.md 与 a.md
    同页）。返回 / 连接的 canonical 路径。
    """
    if not isinstance(path, str) or not path:
        raise _invalid(f"path 须非空 str: {path!r}")
    try:  # 孤代理（JSON 反序列化可产）拒——下游 sha256 encode 裸异常面
        path.encode("utf-8")
    except UnicodeEncodeError:
        raise _invalid("path 须可 UTF-8 编码") from None
    if any(c in _CTRL for c in path):
        raise _invalid("path 禁控制字符")
    if path.startswith("/"):
        raise _invalid("path 禁前导 /")
    segs = path.split("/")
    if segs[0] == "wiki":  # 词法快径（先于归一）
        raise _invalid("path 禁 wiki 首段")
    if any(s == "" or s == ".." for s in segs):
        raise _invalid("path 禁空段/穿越段")
    canonical = posixpath.normpath(path)
    if canonical == ".":
        raise _invalid("path 归一后为空")
    if canonical.split("/")[0] == "wiki":  # 归一后同判（./wiki 等绕过形）
        raise _invalid("path 禁 wiki 首段")
    return canonical


def page_id(canonical_path: str) -> str:
    """canonical path → wp-<sha256(path)[:16]>（id 派生单源）。"""
    digest = hashlib.sha256(canonical_path.encode("utf-8")).hexdigest()
    return "wp-" + digest[:16]


@dataclass(frozen=True)
class WikiPage:
    """wiki_page 资源：store 全版本持久化的纯数据形（version 0＝待
    store 分配）。tombstone 形状＝deleted 严格 True＋content=""＋
    content_sha256＝sha256("")（空串摘要，非字面空串——契约强制
    hash＝sha256(content)）；活页 deleted False。"""

    id: str
    type: str
    path: str
    content: str
    version: int
    content_sha256: str
    created_by_principal_id: str
    created_at_ms: int
    updated_at_ms: int
    deleted: bool

    def __post_init__(self):
        if self.type != PAGE_TYPE:
            raise _invalid(f"type 恒 '{PAGE_TYPE}'")
        if not isinstance(self.id, str) or not _RE_PAGE_ID.fullmatch(self.id):
            raise _invalid("id 须形如 wp-<16hex>")
        canonical = normalize(self.path)  # path 须 canonical（单源同闸）
        if canonical != self.path:
            raise _invalid(f"path 须 canonical: {self.path!r}")
        if self.id != page_id(canonical):
            raise _invalid("id 须 wp-<sha256(canonical path)[:16]>")
        if not isinstance(self.content, str):
            raise _invalid("content 须 str")
        try:  # 孤代理拒（hash/存储 encode 面，同 normalize 单源闸）
            self.content.encode("utf-8")
        except UnicodeEncodeError:
            raise _invalid("content 须可 UTF-8 编码") from None
        if type(self.version) is not int or self.version < 0:
            raise _invalid("version 须非负 int（bool 拒；0＝待 store 分配）")
        if (not isinstance(self.content_sha256, str)
                or not _RE_HASH.fullmatch(self.content_sha256)):
            raise _invalid("content_sha256 须小写 64 位 hex")
        if (not isinstance(self.created_by_principal_id, str)
                or not self.created_by_principal_id):
            raise _invalid("created_by_principal_id 须非空 str")
        for name in ("created_at_ms", "updated_at_ms"):
            if type(getattr(self, name)) is not int:
                raise _invalid(f"{name} 须 int 毫秒时间戳（bool 拒）")
        if type(self.deleted) is not bool:
            raise _invalid("deleted 须严格 bool（活页 False/tombstone True）")
