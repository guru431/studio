//! WordprocessingML для расшифровок, сканов и переводов. ZIP собирает вызывающий код.
use crate::markup::{Block, parse};
use crate::sheets::{Grid, Slot, escaped, string_grid};
use crate::text::trim;
use pyo3::prelude::*;
use std::collections::HashMap;
use std::fmt::Write;
use std::rc::Rc;

const NS: &str = r#"xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main""#;
const PROLOG: &str = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>"#;
type Parts = (String, String);

fn simple(text: &str, bold: bool, title: bool) -> String {
    let props = if title {
        r#"<w:rPr><w:b/><w:sz w:val="32"/></w:rPr>"#
    } else if bold {
        "<w:rPr><w:b/></w:rPr>"
    } else {
        ""
    };
    format!(
        r#"<w:p><w:r>{props}<w:t xml:space="preserve">{}</w:t></w:r></w:p>"#,
        escaped(text)
    )
}

fn paragraph(
    text: &str,
    rtl: bool,
    heading: Option<usize>,
    number: Option<(usize, usize)>,
    bold: bool,
) -> String {
    let mut xml = String::from("<w:p>");
    if rtl || heading.is_some() || number.is_some() {
        xml.push_str("<w:pPr>");
        if let Some(level) = heading {
            write!(xml, r#"<w:pStyle w:val="Heading{level}"/>"#).unwrap();
        }
        if let Some((id, level)) = number {
            write!(
                xml,
                r#"<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{id}"/></w:numPr>"#
            )
            .unwrap();
        }
        if rtl {
            xml.push_str("<w:bidi/>");
        }
        xml.push_str("</w:pPr>");
    }
    xml.push_str("<w:r>");
    if bold || rtl {
        xml.push_str("<w:rPr>");
        if bold {
            xml.push_str("<w:b/>");
        }
        if rtl {
            xml.push_str("<w:rtl/>");
        }
        xml.push_str("</w:rPr>");
    }
    for (i, s) in text.split('\t').enumerate() {
        if i != 0 {
            xml.push_str("<w:tab/>");
        }
        write!(xml, r#"<w:t xml:space="preserve">{}</w:t>"#, escaped(s)).unwrap();
    }
    xml.push_str("</w:r></w:p>");
    xml
}

fn table(
    grid: Grid<Rc<str>>,
    rtl: bool,
    header: bool,
    mut cell: impl FnMut(&str, usize, bool) -> PyResult<String>,
) -> PyResult<String> {
    let width = grid.first().map_or(1, Vec::len).max(1);
    let col = 9638 / width; // ширина A4 с полями по 2 см в твипах
    let mut xml = String::from("<w:tbl><w:tblPr>");
    if rtl {
        xml.push_str("<w:bidiVisual/>");
    }
    xml.push_str(r#"<w:tblW w:w="0" w:type="auto"/><w:tblBorders>"#);
    for side in ["top", "left", "bottom", "right", "insideH", "insideV"] {
        write!(
            xml,
            r#"<w:{side} w:val="single" w:sz="4" w:space="0" w:color="auto"/>"#
        )
        .unwrap();
    }
    xml.push_str("</w:tblBorders></w:tblPr><w:tblGrid>");
    for _ in 0..width {
        write!(xml, r#"<w:gridCol w:w="{col}"/>"#).unwrap();
    }
    xml.push_str("</w:tblGrid>");
    for (n, row) in grid.into_iter().enumerate() {
        xml.push_str("<w:tr>");
        if header && n == 0 {
            xml.push_str("<w:trPr><w:tblHeader/></w:trPr>");
        }
        for (k, slot) in row.into_iter().enumerate() {
            let span = match &slot {
                Slot::Covered => continue,
                Slot::Empty => 1,
                Slot::Up(c) | Slot::Origin(c) => c.1,
            };
            write!(
                xml,
                r#"<w:tc><w:tcPr><w:tcW w:w="{}" w:type="dxa"/>"#,
                col * span
            )
            .unwrap();
            if span > 1 {
                write!(xml, r#"<w:gridSpan w:val="{span}"/>"#).unwrap();
            }
            match &slot {
                Slot::Origin(c) if c.2 > 1 => xml.push_str(r#"<w:vMerge w:val="restart"/>"#),
                Slot::Up(_) => xml.push_str("<w:vMerge/>"),
                _ => {}
            }
            xml.push_str("</w:tcPr>");
            if let Slot::Origin((s, _, _, bold)) = slot {
                xml.push_str(&cell(&s, k, bold)?);
            } else {
                xml.push_str("<w:p/>");
            }
            xml.push_str("</w:tc>");
        }
        xml.push_str("</w:tr>");
    }
    xml.push_str("</w:tbl>");
    Ok(xml)
}

#[derive(Default)]
struct Document {
    nums: Vec<(usize, usize, usize)>,
    open: HashMap<(usize, char), (usize, usize)>,
}

impl Document {
    fn number(&mut self, level: usize, value: usize, mark: char) -> usize {
        self.open.retain(|(n, _), _| *n <= level);
        let id = match self.open.get(&(level, mark)) {
            Some((id, next)) if *next == value => *id,
            _ => {
                self.nums
                    .push((if mark == '.' { 1 } else { 2 }, level, value));
                self.nums.len() + 1
            }
        };
        self.open.insert((level, mark), (id, value + 1));
        id
    }

    fn render(
        &mut self,
        py: Python<'_>,
        text: &str,
        markdown: bool,
        rtl: bool,
    ) -> PyResult<String> {
        let items = if markdown {
            parse(py, text)?
        } else {
            text.split('\n')
                .filter(|s| !trim(s).is_empty())
                .map(|s| Block::Paragraph(s.to_owned()))
                .collect()
        };
        let mut xml = String::new();
        for block in items {
            if !matches!(block, Block::Item(..)) {
                self.open.clear();
            }
            let element = match block {
                Block::Paragraph(s) => paragraph(&s, rtl, None, None, false),
                Block::Heading(level, s) => paragraph(&s, rtl, Some(level), None, false),
                Block::Item(num, level, s) => {
                    let id = if let Some((value, mark)) = num {
                        self.number(level, value, mark)
                    } else {
                        self.open.retain(|(n, _), _| *n < level);
                        1
                    };
                    paragraph(&s, rtl, None, Some((id, level)), false)
                }
                Block::Table(rows, _) => {
                    if xml.ends_with("</w:tbl>") {
                        xml.push_str("<w:p/>");
                    }
                    table(string_grid(rows), rtl, false, |s, _, bold| {
                        Ok(paragraph(s, rtl, None, None, bold))
                    })?
                }
            };
            xml.push_str(&element);
        }
        Ok(xml)
    }

    fn finish(self, title: &str, body: &str) -> Parts {
        let title = simple(title, true, true);
        let document =
            format!("{PROLOG}<w:document {NS}><w:body>{title}{body}</w:body></w:document>");
        let mut nums = format!("{PROLOG}<w:numbering {NS}>");
        for (a, fmt) in ["bullet", "decimal", "decimal"].iter().enumerate() {
            write!(nums, r#"<w:abstractNum w:abstractNumId="{a}">"#).unwrap();
            for level in 0..9 {
                let value = match a {
                    0 => ["•", "◦", "▪"][level % 3].to_owned(),
                    1 => format!("%{}.", level + 1),
                    _ => format!("%{})", level + 1),
                };
                write!(nums,r#"<w:lvl w:ilvl="{level}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{value}"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{}" w:hanging="360"/></w:pPr></w:lvl>"#,720*(level+1)).unwrap();
            }
            nums.push_str("</w:abstractNum>");
        }
        nums.push_str(r#"<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>"#);
        for ((a, level, start), id) in self.nums.into_iter().zip(2..) {
            write!(nums,r#"<w:num w:numId="{id}"><w:abstractNumId w:val="{a}"/><w:lvlOverride w:ilvl="{level}"><w:startOverride w:val="{start}"/></w:lvlOverride></w:num>"#).unwrap();
        }
        nums.push_str("</w:numbering>");
        (document, nums)
    }
}

#[pyfunction]
pub fn word_transcript(title: &str, turns: Vec<(String, String)>) -> Parts {
    let mut body = String::new();
    for (head, text) in turns {
        body.push_str(&simple(&head, true, false));
        body.push_str(&simple(&text, false, false));
    }
    Document::default().finish(title, &body)
}

#[pyfunction]
pub fn word_pages(
    py: Python<'_>,
    title: &str,
    pages: Vec<(String, String, bool)>,
) -> PyResult<Parts> {
    let mut doc = Document::default();
    let mut body = String::new();
    for (head, text, recognized) in pages {
        body.push_str(&simple(&head, true, false));
        if recognized {
            body.push_str(&doc.render(py, &text, true, false)?);
        } else {
            body.push_str(&paragraph(&text, false, None, None, false));
        }
    }
    Ok(doc.finish(title, &body))
}

#[pyfunction]
pub fn word_text(
    py: Python<'_>,
    title: &str,
    text: &str,
    markdown: bool,
    rtl: bool,
) -> PyResult<Parts> {
    let mut doc = Document::default();
    let body = doc.render(py, text, markdown, rtl)?;
    Ok(doc.finish(title, &body))
}

#[pyfunction]
pub fn word_pairs(
    py: Python<'_>,
    title: &str,
    heads: [String; 2],
    pairs: Vec<[String; 2]>,
    markdown: bool,
    rtl: [bool; 2],
) -> PyResult<Parts> {
    let mut doc = Document::default();
    let grid = std::iter::once(heads)
        .chain(pairs)
        .enumerate()
        .map(|(i, row)| {
            row.into_iter()
                .map(|s| Slot::Origin((Rc::from(s), 1, 1, i == 0)))
                .collect()
        })
        .collect();
    let body = table(grid, false, true, |text, col, head| {
        if head {
            return Ok(paragraph(text, rtl[col], None, None, true));
        }
        let mut inner = doc.render(py, text, markdown, rtl[col])?;
        if !inner.ends_with("</w:p>") {
            inner.push_str("<w:p/>");
        }
        Ok(inner)
    })?;
    Ok(doc.finish(title, &body))
}
