#!/usr/bin/env python3
"""Пост-обработка docx (совместимость с WPS/Word, см. references/toc.md навыка docx):
1) удалить пустые <w:pgNumType/> из document.xml;
2) проставить формат номера страницы в instrText колонтитулов по секциям:
   секция 2 (оглавление) — PAGE \\* ROMAN, секция 3 (тело) — PAGE \\* arabic.
"""
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path


def main(path: str) -> int:
    src = Path(path)
    with zipfile.ZipFile(src) as z:
        names = z.namelist()
        data = {n: z.read(n) for n in names}

    doc_xml = data["word/document.xml"].decode("utf-8")

    # 1) пустые pgNumType
    doc_xml, n_removed = re.subn(r"<w:pgNumType/>", "", doc_xml)

    # 2) связка секция -> footerReference r:id (по порядку следования sectPr)
    sect_prs = re.findall(r"<w:sectPr[\s\S]*?</w:sectPr>", doc_xml)
    rels_xml = data["word/_rels/document.xml.rels"].decode("utf-8")
    rid_to_target = dict(re.findall(r'Id="(rId\d+)"[^>]*Target="([^"]+)"', rels_xml))

    section_footers = []  # индекс секции -> список имён footer-файлов
    for sp in sect_prs:
        rids = re.findall(r'<w:footerReference[^>]*r:id="(rId\d+)"', sp)
        targets = [rid_to_target.get(r, "") for r in rids]
        section_footers.append([t.split("/")[-1] for t in targets if "footer" in t])

    print(f"секций: {len(sect_prs)}; pgNumType удалено: {n_removed}")
    for i, footers in enumerate(section_footers, start=1):
        print(f"  секция {i}: footers={footers}")

    def patch_footer(fname: str, fmt: str) -> None:
        key = f"word/{fname}"
        if key not in data:
            print(f"  ! нет файла {key}")
            return
        xml = data[key].decode("utf-8")
        xml, n = re.subn(
            r"(<w:instrText[^>]*>)\s*PAGE\s*(</w:instrText>)",
            rf"\1 PAGE \\* {fmt} \\* MERGEFORMAT \2",
            xml,
        )
        data[key] = xml.encode("utf-8")
        print(f"  {fname}: PAGE -> {fmt} (замен: {n})")

    if len(section_footers) >= 3:
        for fname in section_footers[1]:
            patch_footer(fname, "ROMAN")
        for fname in section_footers[2]:
            patch_footer(fname, "arabic")

    data["word/document.xml"] = doc_xml.encode("utf-8")

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".docx")
    tmp.close()
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED) as z:
        for n in names:
            z.writestr(n, data[n])
    shutil.move(tmp.name, src)
    print("OK:", src)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "output.docx"))
