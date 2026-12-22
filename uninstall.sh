#!/usr/bin/env bash
# agora 卸载薄壳（Req: F453）：定位卸载器单源并调用其 main——逻辑全在
# agorad/uninstaller.py（与 install.sh/installer.py 同取向：shell 只接线）。
# pkg 模式不走本脚本：console script agora-uninstall（pyproject [project.scripts]）。
set -euo pipefail
REPO="$(cd "$(dirname "$0")" && pwd)"
[ -f "$REPO/agorad/uninstaller.py" ] || {
  echo "uninstall: 卸载器缺失（$REPO/agorad/uninstaller.py）——请在仓根运行；pkg 分发用户请用 console script：agora-uninstall" >&2
  exit 1
}
exec env PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}" python3 -c 'import sys
from agorad.uninstaller import main
sys.exit(main())' "$@"
