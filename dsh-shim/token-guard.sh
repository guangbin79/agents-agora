# shellcheck shell=bash  # 仅被两份 verify.sh source，非入口
# Req: F412 mock 牌前缀形面（pi/dsh 两份 verify.sh 共用，dsh-shim/mock-agorad.py 共享夹具同款先例）：前缀形＝mock-(root|worker)- 后接 1–16 位十六进制（完整或截断）＝牌面泄漏；redact_prefix 连同紧随省略号整段置 REDACTED，prefix_leak 同模式扫归档命中即拦——脱敏与守卫独立可判。
redact_prefix() {
  [ -n "${1:-}" ] || return 0  # 空参＝Path("")→cwd 毁灭性改写（R1#1 同源），函数本体守门（R2#2）
  python3 - "$1" <<'P412R'
import re, sys, pathlib
pat = re.compile(rb"mock-(root|worker)-[0-9a-f]{1,16}(\xe2\x80\xa6|\.{3})?")
for p in pathlib.Path(sys.argv[1]).rglob("*"):
    if p.is_file():
        try: b = p.read_bytes(); n = pat.sub(b"REDACTED", b); n != b and p.write_bytes(n)
        except OSError: pass
P412R
}
prefix_leak() { grep -rqE 'mock-(root|worker)-[0-9a-f]{1,16}' "$1"; }
token_guard_selfcheck() {  # Req: F412 自检：verify.sh 每次运行先跑、不依赖容器；样本只进临时目录不进归档面
  local sc ok=yes; sc="$(mktemp -d)" || { echo "[verify] FAIL 守卫自检：mktemp 失败" >&2; exit 3; }
  printf 'sentinel-keeps\nmock-root-0123456789abcdef\n' > "$sc/full.txt"
  printf 'sentinel-keeps\nmock-worker-d3e4d81712bfb...\n' > "$sc/trunc.txt"
  printf 'sentinel-keeps\nmock-worker-d3e4d81712bfb…\n' > "$sc/trunc-utf8.txt"
  prefix_leak "$sc/full.txt" && prefix_leak "$sc/trunc.txt" && prefix_leak "$sc/trunc-utf8.txt" || ok=no
  redact_prefix "$sc"; prefix_leak "$sc" && ok=no
  for f in "$sc"/*.txt; do if ! { grep -q sentinel-keeps "$f" && grep -qx REDACTED "$f"; }; then ok=no; break; fi; done  # R2#1：哨兵存活＋省略号整段消费（REDACTED 后无 .../… 残留）
  rm -rf "$sc"; [ "$ok" = yes ] || { echo "[verify] FAIL 守卫自检：前缀形样本未拦/脱敏后仍命中/哨兵或整段性失守" >&2; exit 3; }
}
