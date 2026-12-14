#!/usr/bin/env bash
# Сборка спецификации: промежуточный .docx в build/ -> проверка -> Markdown в download/.
# Файлы .docx и .pdf в download/ не трогаются: они выпускаются только по явному указанию заказчика.
set -euo pipefail
cd "$(dirname "$0")"

BUILD=/home/z/my-project/build
mkdir -p "$BUILD"

export OUT_PATH="$BUILD/Библиотекарь_требования_и_архитектура.docx"
export SPEC_DOCX="$OUT_PATH"
export SPEC_MD="/home/z/my-project/download/Библиотекарь_требования_и_архитектура.md"

echo "== 1. docx (промежуточный, в build/)"
node generate_docx.js
echo "== 2. пост-обработка docx"
python3 patch_docx.py "$SPEC_DOCX"
echo "== 3. проверка docx"
python3 verify_docx.py
echo "== 4. docx -> markdown"
python3 docx_to_md.py
echo "== 5. проверка markdown"
python3 verify_md.py
