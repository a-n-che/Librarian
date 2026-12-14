"use strict";
/** Сборка документа: обложка R1 (GO-1), оглавление (римская нумерация), тело (арабская с 1). */
const {
  Document, Packer, Paragraph, TextRun, Header, Footer, PageNumber,
  AlignmentType, SectionType, NumberFormat, TableOfContents, PageBreak,
} = require("docx");
const fs = require("fs");
const path = require("path");

const lib = require("./docx_lib.js");
const content1 = require("./docx_content_1.js");
const content2 = require("./docx_content_2.js");
const content3 = require("./docx_content_3.js");

// Путь задаётся переменной OUT_PATH (промежуточная сборка в build/), по умолчанию — download/.
const OUT_PATH = process.env.OUT_PATH || "/home/z/my-project/download/Библиотекарь_требования_и_архитектура.docx";

const FONT_BODY = lib.FONT_BODY;
const pgSize = { width: 11906, height: 16838 };
const pgMargin = { top: 1440, bottom: 1440, left: 1701, right: 1417 };

// ── Обложка ──
const coverConfig = {
  title: "«Библиотекарь»",
  subtitle: "Система организации баз знаний и полнотекстового поиска",
  englishLabel: "REQUIREMENTS SPECIFICATION",
  metaLines: [
    "Документ: спецификация требований и предложение архитектуры",
    "Основа: «Описание функций приложения.md», Convert-Library.ps1",
    "Версия: 1.2 (анонимный доступ, реестр вопросов)",
    "Дата: 27 ноября 2026 г.",
  ],
  footerLeft: "Подготовлено: аналитик требований",
  footerRight: "2026",
};

// ── Колонтитулы ──
function pageNumFooter() {
  return new Footer({
    children: [new Paragraph({
      alignment: AlignmentType.CENTER,
      spacing: { line: 240 },
      children: [new TextRun({ children: [PageNumber.CURRENT], size: 18, color: "808080", font: FONT_BODY })],
    })],
  });
}

function bodyHeader() {
  return new Header({
    children: [new Paragraph({
      alignment: AlignmentType.CENTER,
      spacing: { line: 240 },
      children: [new TextRun({
        text: "«Библиотекарь» — требования и архитектура",
        size: 18, color: "888888", font: FONT_BODY,
      })],
    })],
  });
}

// ── Оглавление (титул без Heading-стиля, поле TOC, подсказка, без PageBreak в конце секции) ──
const tocChildren = [
  new Paragraph({
    alignment: AlignmentType.CENTER,
    spacing: { before: 480, after: 360, line: 368, lineRule: "atLeast" },
    children: [new TextRun({ text: "СОДЕРЖАНИЕ", bold: true, size: 32, color: lib.P.headingColor, font: FONT_BODY })],
  }),
  new TableOfContents("Содержание", { hyperlink: true, headingStyleRange: "1-3" }),
  new Paragraph({
    spacing: { before: 200, line: 312 },
    children: [new TextRun({
      text: "Примечание: оглавление построено на кодах полей. После редактирования документа обновите номера страниц: щёлкните по оглавлению правой кнопкой мыши и выберите «Обновить поле».",
      italics: true, size: 18, color: "888888", font: FONT_BODY,
    })],
  }),
];

// ── Документ ──
const doc = new Document({
  creator: "Аналитик требований",
  title: "«Библиотекарь» — спецификация требований и предложение архитектуры",
  description: "Требования и архитектура приложения «Библиотекарь» до начала разработки",
  styles: {
    default: {
      document: {
        run: { font: FONT_BODY, size: 24, color: "000000" },
        paragraph: { spacing: { line: 312 } },
      },
      heading1: {
        run: { font: FONT_BODY, size: 32, bold: true, color: lib.P.headingColor },
        paragraph: { spacing: { before: 360, after: 180, line: 368 }, outlineLevel: 0 },
      },
      heading2: {
        run: { font: FONT_BODY, size: 30, bold: true, color: lib.P.headingColor },
        paragraph: { spacing: { before: 280, after: 140, line: 345 }, outlineLevel: 1 },
      },
      heading3: {
        run: { font: FONT_BODY, size: 28, bold: true, color: lib.P.headingColor },
        paragraph: { spacing: { before: 220, after: 110, line: 322 }, outlineLevel: 2 },
      },
    },
  },
  sections: [
    {
      // Секция 1: обложка — поля 0, без колонтитулов, без номера страницы
      properties: {
        page: { size: pgSize, margin: { top: 0, bottom: 0, left: 0, right: 0 } },
      },
      children: lib.buildCoverR1(coverConfig),
    },
    {
      // Секция 2: оглавление — римские номера с 1
      properties: {
        type: SectionType.NEXT_PAGE,
        page: {
          size: pgSize, margin: pgMargin,
          pageNumbers: { start: 1, formatType: NumberFormat.UPPER_ROMAN },
        },
      },
      footers: { default: pageNumFooter() },
      children: tocChildren,
    },
    {
      // Секция 3: тело — арабские номера с 1
      properties: {
        type: SectionType.NEXT_PAGE,
        page: {
          size: pgSize, margin: pgMargin,
          pageNumbers: { start: 1, formatType: NumberFormat.DECIMAL },
        },
      },
      headers: { default: bodyHeader() },
      footers: { default: pageNumFooter() },
      children: [].concat(content1, content2, content3),
    },
  ],
});

Packer.toBuffer(doc).then(function (buf) {
  fs.mkdirSync(path.dirname(OUT_PATH), { recursive: true });
  fs.writeFileSync(OUT_PATH, buf);
  console.log("OK:", OUT_PATH, (buf.length / 1024).toFixed(0) + " KB");
}).catch(function (e) {
  console.error("FAIL:", e);
  process.exit(1);
});
