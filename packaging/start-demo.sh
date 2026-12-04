#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -x "./Spec2Manual" ]]; then
  echo "Spec2Manual binary not found in this folder." >&2
  exit 1
fi
./Spec2Manual demo
echo
echo "Demo finished. Open the runs/ folder to view manuals and screenshots."
