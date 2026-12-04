#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

VENV="${ROOT}/.venv-build"
BROWSERS="${ROOT}/build/ms-playwright"
DIST="${ROOT}/dist"
APPDIR="${DIST}/Spec2Manual"

if [[ ! -x "${VENV}/bin/python" ]]; then
  python3 -m venv "${VENV}"
  "${VENV}/bin/python" -m pip install --upgrade pip --quiet
fi
"${VENV}/bin/python" -m pip install -e ".[bundle]" --quiet

export PLAYWRIGHT_BROWSERS_PATH="${BROWSERS}"
if ! ls "${BROWSERS}"/chromium-* >/dev/null 2>&1; then
  "${VENV}/bin/python" -m playwright install chromium
fi

rm -rf "${DIST}/Spec2Manual" "${ROOT}/build/pyinstaller"
"${VENV}/bin/python" -m PyInstaller --clean --noconfirm \
  --distpath "${DIST}" --workpath "${ROOT}/build/pyinstaller" \
  packaging/spec2manual.spec

cp README.md LICENSE THIRD_PARTY_NOTICES.md "${APPDIR}/"
cp packaging/start-demo.cmd packaging/start-demo.sh "${APPDIR}/"
chmod +x "${APPDIR}/start-demo.sh"
cp -R docs "${APPDIR}/"

VERSION="$("${VENV}/bin/python" -c 'import spec2manual; print(spec2manual.__version__)')"
ZIP="${DIST}/spec2manual-agent-linux-x64-${VERSION}.zip"
rm -f "${ZIP}"
(cd "${DIST}" && zip -qr "$(basename "${ZIP}")" Spec2Manual)
echo "构建完成：${APPDIR}"
echo "压缩包：${ZIP}"
