"use strict";
/**
 * Библиотека построения docx: палитра GO-1, шрифты, хелперы (заголовки, абзацы,
 * таблицы, рисунки, обложка R1). Русский документ, профиль A (формальный отчёт).
 */
const {
  Paragraph, TextRun, Table, TableRow, TableCell, ImageRun, PageBreak,
  AlignmentType, HeadingLevel, WidthType, BorderStyle, ShadingType,
  TableLayoutType,
} = require("docx");
const fs = require("fs");
const path = require("path");

// ── Палитра GO-1 (Graphite Orange, дизайн-система навыка docx) ──
const P = {
  coverBg: "1A2330",
  accent: "D4875A",
  headingColor: "1A2330",
  cover: {
    bg: "1A2330", accent: "D4875A",
    titleColor: "FFFFFF", subtitleColor: "B0B8C0",
    metaColor: "90989F", footerColor: "687078",
  },
  table: {
    headerBg: "D4875A", headerText: "FFFFFF",
    accentLine: "D4875A", innerLine: "DDD0C8", surface: "F8F0EB",
  },
};

const FONT_BODY = { ascii: "Times New Roman", hAnsi: "Times New Roman", eastAsia: "SimSun" };
const FONT_SANS = { ascii: "Arial", hAnsi: "Arial", eastAsia: "SimHei" };

const NB = { style: BorderStyle.NONE, size: 0, color: "FFFFFF" };
const noBorders = { top: NB, bottom: NB, left: NB, right: NB };
const allNoBorders = { top: NB, bottom: NB, left: NB, right: NB, insideHorizontal: NB, insideVertical: NB };

// ── Счётчики таблиц и рисунков ──
let tableNo = 0;
let figNo = 0;

// ── Инлайн-разметка: **жирный** ──
function mkRuns(text, opt) {
  const o = opt || {};
  const out = [];
  const parts = String(text).split("**");
  for (let i = 0; i < parts.length; i++) {
    if (parts[i] === "") continue;
    out.push(new TextRun({
      text: parts[i],
      bold: i % 2 === 1 ? true : (o.bold || undefined),
      italics: o.italics || undefined,
      size: o.size || 24,
      color: o.color || "000000",
      font: o.font || FONT_BODY,
    }));
  }
  if (out.length === 0) out.push(new TextRun({ text: " ", size: o.size || 24, font: o.font || FONT_BODY }));
  return out;
}

// Абзац основного текста: выравнивание по ширине, красная строка 1,25 см, 1.3x
function p(text, opt) {
  return new Paragraph({
    alignment: AlignmentType.JUSTIFIED,
    indent: { firstLine: 709 },
    spacing: { line: 312, after: 120 },
    children: mkRuns(text, opt),
  });
}

// Абзац без красной строки (вопросы, подписи, вводные к спискам)
function pL(text, opt) {
  return new Paragraph({
    alignment: AlignmentType.JUSTIFIED,
    spacing: { line: 312, after: 120 },
    children: mkRuns(text, opt),
  });
}

function h1(text) {
  return new Paragraph({
    heading: HeadingLevel.HEADING_1,
    alignment: AlignmentType.CENTER,
    keepNext: true,
    spacing: { before: 360, after: 180, line: 368, lineRule: "atLeast" },
    children: [new TextRun({ text, bold: true, size: 32, color: P.headingColor, font: FONT_BODY })],
  });
}

function h2(text) {
  return new Paragraph({
    heading: HeadingLevel.HEADING_2,
    keepNext: true,
    spacing: { before: 280, after: 140, line: 345, lineRule: "atLeast" },
    children: [new TextRun({ text, bold: true, size: 30, color: P.headingColor, font: FONT_BODY })],
  });
}

function h3(text) {
  return new Paragraph({
    heading: HeadingLevel.HEADING_3,
    keepNext: true,
    spacing: { before: 220, after: 110, line: 322, lineRule: "atLeast" },
    children: [new TextRun({ text, bold: true, size: 28, color: P.headingColor, font: FONT_BODY })],
  });
}

// Маркированный список: по одному пункту на строку, выравнивание по левому краю
function bullets(items) {
  return items.map(function (t) {
    return new Paragraph({
      bullet: { level: 0 },
      alignment: AlignmentType.LEFT,
      spacing: { line: 312, after: 60 },
      children: mkRuns(t),
    });
  });
}

// Ячейка таблицы: текст, переносы строк "\n", параметры
function cell(text, opt) {
  const o = opt || {};
  const lines = String(text).split("\n");
  return new TableCell({
    width: o.width,
    shading: o.shading,
    margins: { top: 60, bottom: 60, left: 120, right: 120 },
    children: lines.map(function (ln) {
      return new Paragraph({
        alignment: AlignmentType.LEFT,
        spacing: { line: 312 },
        children: mkRuns(ln, { size: o.size || 21, bold: o.bold, color: o.color }),
      });
    }),
  });
}

// Таблица в стиле Horizontal-Only (дизайн-система): подпись + таблица
// headers: массив строк; rows: массив массивов; widths: проценты колонок
function tbl(caption, headers, rows, widths) {
  tableNo++;
  const headerRow = new TableRow({
    tableHeader: true,
    cantSplit: true,
    children: headers.map(function (t, i) {
      return cell(t, {
        bold: true, color: P.table.headerText, width: { size: widths[i], type: WidthType.PERCENTAGE },
        shading: { type: ShadingType.CLEAR, fill: P.table.headerBg },
      });
    }),
  });
  const dataRows = rows.map(function (r) {
    return new TableRow({
      cantSplit: true,
      children: r.map(function (t, i) {
        return cell(t, { width: { size: widths[i], type: WidthType.PERCENTAGE } });
      }),
    });
  });
  const table = new Table({
    width: { size: 100, type: WidthType.PERCENTAGE },
    layout: TableLayoutType.FIXED,
    borders: {
      top: { style: BorderStyle.SINGLE, size: 4, color: P.table.accentLine },
      bottom: { style: BorderStyle.SINGLE, size: 4, color: P.table.accentLine },
      left: NB, right: NB,
      insideHorizontal: { style: BorderStyle.SINGLE, size: 2, color: P.table.innerLine },
      insideVertical: NB,
    },
    rows: [headerRow].concat(dataRows),
  });
  const captionPara = new Paragraph({
    keepNext: true,
    alignment: AlignmentType.LEFT,
    spacing: { before: 160, after: 80, line: 312 },
    children: mkRuns("Таблица " + tableNo + ". " + caption, { bold: true, size: 21, color: "404040" }),
  });
  const spacerAfter = new Paragraph({ spacing: { after: 80, line: 240 }, children: [new TextRun({ text: " ", size: 12 })] });
  return [captionPara, table, spacerAfter];
}

// Рисунок: PNG из scripts/assets, размеры из dims.json, подпись под рисунком
function fig(pngName, caption, displayWidth) {
  const assetsDir = path.join(__dirname, "assets");
  const data = fs.readFileSync(path.join(assetsDir, pngName));
  const dims = JSON.parse(fs.readFileSync(path.join(assetsDir, "dims.json"), "utf8"));
  const d = dims[pngName];
  const w = displayWidth || 560;
  const h = Math.round(w * d.h / d.w);
  figNo++;
  return [
    new Paragraph({
      alignment: AlignmentType.CENTER,
      keepNext: true,
      spacing: { before: 160, after: 60 },
      children: [new ImageRun({ data: data, transformation: { width: w, height: h }, type: "png" })],
    }),
    new Paragraph({
      alignment: AlignmentType.CENTER,
      spacing: { after: 160, line: 312 },
      children: [new TextRun({
        text: "Рисунок " + figNo + ". " + caption,
        italics: true, size: 20, color: "555555", font: FONT_BODY,
      })],
    }),
  ];
}

// ── Обложка R1 (Pure Paragraph Left), адаптация под кириллицу ──
function estimateTextWidthTw(text, pt) {
  let w = 0;
  for (const ch of text) {
    const code = ch.codePointAt(0);
    const isCJK = (code >= 0x4e00 && code <= 0x9fff) || (code >= 0x3000 && code <= 0x303f) || (code >= 0xff00 && code <= 0xffef);
    w += isCJK ? pt * 20 : pt * 11;
  }
  return w;
}

function splitTitleLinesRu(title, maxWidthTwips, pt) {
  if (estimateTextWidthTw(title, pt) <= maxWidthTwips) return [title];
  const words = title.split(" ");
  const lines = [];
  let cur = "";
  for (const word of words) {
    const cand = cur ? cur + " " + word : word;
    if (estimateTextWidthTw(cand, pt) <= maxWidthTwips || !cur) {
      cur = cand;
    } else {
      lines.push(cur);
      cur = word;
    }
  }
  if (cur) lines.push(cur);
  if (lines.length > 1 && lines[lines.length - 1].length <= 2) {
    const last = lines.pop();
    lines[lines.length - 1] += " " + last;
  }
  return lines;
}

function calcTitleLayout(title, maxWidthTwips, preferredPt, minPt) {
  let titlePt = preferredPt || 40;
  const floor = minPt || 24;
  let lines = splitTitleLinesRu(title, maxWidthTwips, titlePt);
  while (titlePt > floor && lines.length > 3) {
    titlePt -= 2;
    lines = splitTitleLinesRu(title, maxWidthTwips, titlePt);
  }
  return { titlePt: titlePt, titleLines: lines };
}

function calcCoverSpacing(params) {
  const titleLineCount = params.titleLineCount || 1;
  const titlePt = params.titlePt || 36;
  const hasSubtitle = !!params.hasSubtitle;
  const hasEnglishLabel = !!params.hasEnglishLabel;
  const metaLineCount = params.metaLineCount || 0;
  const fixedHeight = params.fixedHeight || 800;
  const SAFETY = 1200;
  const usableHeight = 16838 - SAFETY;
  const titleHeight = titleLineCount * (titlePt * 23 + 200);
  const subtitleHeight = hasSubtitle ? (12 * 23 + 600) : 0;
  const englishLabelHeight = hasEnglishLabel ? (9 * 23 + 600) : 0;
  const metaHeight = metaLineCount * (10 * 23 + 100);
  const implicitParaHeight = 3 * 300;
  const contentHeight = titleHeight + subtitleHeight + englishLabelHeight + metaHeight + fixedHeight + implicitParaHeight;
  const remainingSpace = usableHeight - contentHeight;
  const safeRemaining = Math.max(remainingSpace, 400);
  const FOOTER_MIN = 800;
  const rawTop = Math.floor(safeRemaining * 0.45);
  const rawBottom = Math.floor(safeRemaining * 0.45);
  const bottomSpacing = Math.max(rawBottom, FOOTER_MIN);
  const topSpacing = Math.max(rawTop - Math.max(0, FOOTER_MIN - rawBottom), 400);
  const midSpacing = Math.max(safeRemaining - topSpacing - bottomSpacing, 0);
  return { topSpacing: topSpacing, midSpacing: midSpacing, bottomSpacing: bottomSpacing };
}

// Обложка R1: тёмный фон на всю страницу, левое выравнивание, без вложенных таблиц
function buildCoverR1(config) {
  const C = P.cover;
  const padL = 1200;
  const padR = 800;
  const availableWidth = 11906 - padL - padR - 300;
  const layout = calcTitleLayout(config.title, availableWidth, 40, 24);
  const titlePt = layout.titlePt;
  const titleLines = layout.titleLines;
  const titleSize = titlePt * 2;
  const spacing = calcCoverSpacing({
    titleLineCount: titleLines.length,
    titlePt: titlePt,
    hasSubtitle: !!config.subtitle,
    hasEnglishLabel: !!config.englishLabel,
    metaLineCount: (config.metaLines || []).length,
    fixedHeight: 400,
  });
  const accentLeft = { style: BorderStyle.SINGLE, size: 8, color: C.accent, space: 12 };
  const children = [];

  children.push(new Paragraph({ spacing: { before: spacing.topSpacing } }));

  if (config.englishLabel) {
    children.push(new Paragraph({
      indent: { left: padL, right: padR },
      spacing: { after: 500 },
      border: { bottom: { style: BorderStyle.SINGLE, size: 6, color: C.accent, space: 8 } },
      children: [new TextRun({
        text: config.englishLabel.split("").join("  "),
        size: 18, color: C.accent, font: FONT_SANS, characterSpacing: 40,
      })],
    }));
  }

  for (let i = 0; i < titleLines.length; i++) {
    children.push(new Paragraph({
      indent: { left: padL },
      spacing: {
        after: i < titleLines.length - 1 ? 100 : 300,
        line: Math.ceil(titlePt * 23), lineRule: "atLeast",
      },
      children: [new TextRun({
        text: titleLines[i], size: titleSize, bold: true,
        color: C.titleColor, font: FONT_SANS,
      })],
    }));
  }

  if (config.subtitle) {
    children.push(new Paragraph({
      indent: { left: padL, right: padR },
      spacing: { after: 800, line: 400, lineRule: "atLeast" },
      children: [new TextRun({ text: config.subtitle, size: 24, color: C.subtitleColor, font: FONT_SANS })],
    }));
  }

  for (const line of (config.metaLines || [])) {
    children.push(new Paragraph({
      indent: { left: padL + 200, right: padR },
      spacing: { after: 80, line: 312 },
      border: { left: accentLeft },
      children: [new TextRun({ text: line, size: 24, color: C.metaColor, font: FONT_SANS })],
    }));
  }

  children.push(new Paragraph({ spacing: { before: spacing.bottomSpacing } }));

  children.push(new Paragraph({
    indent: { left: padL, right: padR },
    border: { top: { style: BorderStyle.SINGLE, size: 2, color: C.accent, space: 8 } },
    spacing: { before: 200 },
    children: [
      new TextRun({ text: config.footerLeft || "", size: 16, color: C.footerColor, font: FONT_SANS }),
      new TextRun({ text: "                                        ", size: 16, color: C.footerColor, font: FONT_SANS }),
      new TextRun({ text: config.footerRight || "", size: 16, color: C.footerColor, font: FONT_SANS }),
    ],
  }));

  return [new Table({
    width: { size: 100, type: WidthType.PERCENTAGE },
    layout: TableLayoutType.FIXED,
    borders: allNoBorders,
    rows: [new TableRow({
      height: { value: 16838, rule: "exact" },
      children: [new TableCell({
        shading: { type: ShadingType.CLEAR, fill: C.bg },
        borders: noBorders,
        verticalAlign: "top",
        children: children,
      })],
    })],
  })];
}

module.exports = {
  P: P, FONT_BODY: FONT_BODY, FONT_SANS: FONT_SANS,
  NB: NB, noBorders: noBorders, allNoBorders: allNoBorders,
  mkRuns: mkRuns, p: p, pL: pL, h1: h1, h2: h2, h3: h3,
  bullets: bullets, tbl: tbl, fig: fig, buildCoverR1: buildCoverR1,
};
