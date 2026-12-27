"""Req: F461 — gitstore._safe 路径注入安全性质测试（形式化合同测试臂）。

仓内无 hypothesis：手写代表集＋确定性循环穷举边缘形态。性质：
∀str 输入，_safe 要么抛 StorageError（拒绝型非清洗型），要么恒等返回且
返回值 fullmatch _ID_CHARSET（白名单单段——无 /、不以点开头，.. 与 .git
形态不可过，引号/非 ASCII/控制符不入路径）；_bucket ∀str key 输出恒配
r"[0-9a-f]{2}/[0-9a-f]{2}" 且确定（同 key 同值）。
"""
import re
import unittest

from agorad import gitstore

# 独立判别集（字面量，与编译后 regex 同源不同实现——防白名单放宽变异存活）
_ALNUM = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
             "abcdefghijklmnopqrstuvwxyz")
_CLASS = _ALNUM | set("._:@+-")


def _accepts(s) -> bool:
    """恒等臂校验（含白名单派生断言）；StorageError 即拒绝臂 False。"""
    try:
        r = gitstore._safe(s)
    except gitstore.StorageError:
        return False
    assert r == s
    assert gitstore._ID_CHARSET.fullmatch(r)
    assert not r.startswith(".") and "/" not in r
    return True


class TestSafePathProperty(unittest.TestCase):
    """Req: F461 — ∀str xor 性质＋边界代表集＋边缘形态穷举。"""

    def test_boundary_representatives(self):  # Req: F461 边界集逐点判别
        for s in ["a", "0", "a..", "ag-6b2b75d07f5937", "ses-xxx",
                  "ses_d4adc12f", "ag:1+2_3-4", "A9.z:q+w_x-y", "z" * 64]:
            self.assertTrue(_accepts(s), s)
        for s in ["", "..", "...", ".git", ".:", "a/b", "a b", "路径段",
                  "\n", "\r", "\t", "\x00", "\x1b", "\x7f", "@a", "+a",
                  "-a", "a'b", 'a"b', "a$b", "a;rm", "..;", "a\nb"]:
            self.assertFalse(_accepts(s), s)

    def test_exhaustive_edge_shapes(self):  # Req: F461 单字符边缘形态穷举（判定入断言）
        alphabet = [chr(c) for c in range(32, 127)] + [
            "\n", "\r", "\t", "\x00", "\x0b", "\x0c", "\x1b", "\x7f",
            "中", "’"]
        for c in alphabet:
            self.assertEqual(_accepts(c), c in _ALNUM, repr(c))
            self.assertEqual(_accepts("a" + c), c in _CLASS, repr(c))
            self.assertEqual(_accepts(c + "a"), c in _ALNUM, repr(c))

    def test_bucket_property(self):  # Req: F461 _bucket 桶形＋确定性
        for key in ["", "ses-xxx", "ag-6b2b75d07f5937", "a/b", "中", "\n",
                    "x" * 1000]:
            b = gitstore._bucket(key)
            self.assertEqual(b, gitstore._bucket(key))
            self.assertIsNotNone(
                re.fullmatch(r"[0-9a-f]{2}/[0-9a-f]{2}", b))


if __name__ == "__main__":
    unittest.main()
