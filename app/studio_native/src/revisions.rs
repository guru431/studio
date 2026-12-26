//! Сравнение Word по строкам и по словам. Порядок совпадений соответствует
//! SequenceMatcher с autojunk, включая приоритет ранней позиции слева, затем справа.
use crate::text::{lines, space, word};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::collections::HashMap;
use std::fmt::Write;
use std::ops::Range;

type Run = (&'static str, String);
type Paragraph = (Option<String>, Vec<Run>);
type Plan = (Vec<Paragraph>, usize, Vec<Vec<String>>);

#[derive(Default, Copy, Clone, Debug, PartialEq)]
struct Match {
    a: usize,
    b: usize,
    len: usize,
}

struct Matcher<'a> {
    a: &'a [&'a str],
    b: &'a [&'a str],
    positions: HashMap<&'a str, Vec<usize>>,
}

impl<'a> Matcher<'a> {
    fn new(a: &'a [&'a str], b: &'a [&'a str]) -> Self {
        let mut positions = HashMap::<_, Vec<_>>::new();
        for (i, key) in b.iter().copied().enumerate() {
            positions.entry(key).or_default().push(i);
        }
        if b.len() >= 200 {
            positions.retain(|_, v| v.len() <= b.len() / 100 + 1);
        }
        Self { a, b, positions }
    }

    fn longest(&self, left: Range<usize>, right: Range<usize>) -> Match {
        let mut best = Match {
            a: left.start,
            b: right.start,
            len: 0,
        };
        // Концы цепочек предыдущей строки. Справа налево, чтобы не затирать
        // ещё нужную длину предыдущей диагонали. При равенстве берём меньший j.
        let mut tails = vec![(0usize, 0usize); right.len() + 1];
        for i in left.clone() {
            let Some(indices) = self.positions.get(self.a[i]) else {
                continue;
            };
            let from = indices.partition_point(|&j| j < right.start);
            let until = indices.partition_point(|&j| j < right.end);
            for &j in indices[from..until].iter().rev() {
                let k = j - right.start;
                let (row, prev) = tails[k];
                let len = if row == i { prev + 1 } else { 1 };
                tails[k + 1] = (i + 1, len);
                if len > best.len
                    || len == best.len && i + 1 == best.a + len && j + 1 < best.b + len
                {
                    best = Match {
                        a: i + 1 - len,
                        b: j + 1 - len,
                        len,
                    };
                }
            }
        }
        // Частые элементы исключены только из индекса. Они продолжают совпадение.
        while best.a > left.start
            && best.b > right.start
            && self.a[best.a - 1] == self.b[best.b - 1]
        {
            best.a -= 1;
            best.b -= 1;
            best.len += 1;
        }
        while best.a + best.len < left.end
            && best.b + best.len < right.end
            && self.a[best.a + best.len] == self.b[best.b + best.len]
        {
            best.len += 1;
        }
        best
    }

    fn blocks(&self) -> Vec<Match> {
        let mut pending = vec![(0..self.a.len(), 0..self.b.len())];
        let mut found = Vec::new();
        while let Some((a, b)) = pending.pop() {
            if a.is_empty() || b.is_empty() {
                continue;
            }
            let m = self.longest(a.clone(), b.clone());
            if m.len == 0 {
                continue;
            }
            pending.push((a.start..m.a, b.start..m.b));
            pending.push((m.a + m.len..a.end, m.b + m.len..b.end));
            found.push(m);
        }
        found.sort_unstable_by_key(|m| m.a);
        let mut blocks: Vec<Match> = Vec::new();
        for m in found {
            if let Some(prev) = blocks
                .last_mut()
                .filter(|p| p.a + p.len == m.a && p.b + p.len == m.b)
            {
                prev.len += m.len;
            } else {
                blocks.push(m);
            }
        }
        blocks.push(Match {
            a: self.a.len(),
            b: self.b.len(),
            len: 0,
        });
        blocks
    }
}

fn tokens(line: &str) -> Vec<&str> {
    let class = |c| {
        if word(c) {
            1
        } else if space(c) {
            2
        } else {
            0
        }
    };
    let mut out = Vec::new();
    let mut chars = line.char_indices().peekable();
    while let Some((start, c)) = chars.next() {
        let kind = class(c);
        if kind != 0 {
            while chars.peek().is_some_and(|&(_, v)| class(v) == kind) {
                chars.next();
            }
        }
        out.push(&line[start..chars.peek().map_or(line.len(), |&(i, _)| i)]);
    }
    out
}

fn runs(left: &str, right: &str) -> Vec<Run> {
    let (a, b) = (tokens(left), tokens(right));
    let mut result = Vec::new();
    let (mut i, mut j) = (0, 0);
    for m in Matcher::new(&a, &b).blocks() {
        if i < m.a {
            result.push(("del", a[i..m.a].concat()));
        }
        if j < m.b {
            result.push(("ins", b[j..m.b].concat()));
        }
        if m.len > 0 {
            result.push(("equal", a[m.a..m.a + m.len].concat()));
        }
        i = m.a + m.len;
        j = m.b + m.len;
    }
    result
}

fn plan(before: &str, after: &str) -> Option<Plan> {
    let a: Vec<_> = lines(before).take(20001).collect();
    let b: Vec<_> = lines(after).take(20001).collect();
    if a.len() + b.len() > 20000 {
        return None;
    }
    let mut result = Vec::new();
    let mut pairs = Vec::new();
    let (mut count, mut i, mut j) = (0, 0, 0);
    for m in Matcher::new(&a, &b).blocks() {
        let (old, new) = (&a[i..m.a], &b[j..m.b]);
        for n in 0..old.len().max(new.len()) {
            let left = old.get(n).copied().unwrap_or("");
            let right = new.get(n).copied().unwrap_or("");
            count += 1;
            if count <= 30 {
                pairs.push(vec![
                    left.chars().take(400).collect(),
                    right.chars().take(400).collect(),
                ]);
            }
            result.push((None, runs(left, right)));
        }
        result.extend(
            a[m.a..m.a + m.len]
                .iter()
                .map(|s| (Some(s.to_string()), vec![])),
        );
        i = m.a + m.len;
        j = m.b + m.len;
    }
    Some((result, count, pairs))
}

#[pyfunction]
pub fn revision_plan(py: Python<'_>, before: &str, after: &str) -> PyResult<Plan> {
    py.detach(|| plan(before, after))
        .ok_or_else(|| PyValueError::new_err("слишком много строк для сравнения"))
}

fn run_xml(xml: &mut String, text: &str, deleted: bool) -> PyResult<()> {
    let tag = if deleted { "delText" } else { "t" };
    xml.push_str("<w:r>");
    for (i, part) in text.split('\t').enumerate() {
        if i > 0 {
            xml.push_str("<w:tab/>");
        }
        if part.is_empty() {
            continue;
        }
        write!(xml, "<w:{tag}").unwrap();
        if part.starts_with(space) || part.ends_with(space) {
            xml.push_str(r#" xml:space="preserve""#);
        }
        xml.push('>');
        for ch in part.chars() {
            match ch {
                '&' => xml.push_str("&amp;"),
                '<' => xml.push_str("&lt;"),
                '>' => xml.push_str("&gt;"),
                '\0'..='\u{1f}' | '\u{fffe}' | '\u{ffff}' => {
                    return Err(PyValueError::new_err("недопустимый знак XML"));
                }
                _ => xml.push(ch),
            }
        }
        write!(xml, "</w:{tag}>").unwrap();
    }
    xml.push_str("</w:r>");
    Ok(())
}

// Сразу формируем WordprocessingML, не передавая в Python отдельные слова и правки.
#[pyfunction]
pub fn revision_xml(
    py: Python<'_>,
    before: &str,
    after: &str,
) -> PyResult<(String, usize, Vec<Vec<String>>)> {
    let (paragraphs, count, pairs) = revision_plan(py, before, after)?;
    py.detach(move || {
        let mut xml = String::from(
            r#"<w:body xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">"#,
        );
        let mut id = 0usize;
        for (plain, runs) in paragraphs {
            xml.push_str("<w:p>");
            if let Some(text) = plain.filter(|s| !s.is_empty()) {
                run_xml(&mut xml, &text, false)?;
            }
            for (action, text) in runs {
                if action == "equal" {
                    run_xml(&mut xml, &text, false)?;
                } else {
                    write!(xml, r#"<w:{action} w:id="{id}" w:author="Studio">"#).unwrap();
                    id += 1;
                    run_xml(&mut xml, &text, action == "del")?;
                    write!(xml, "</w:{action}>").unwrap();
                }
            }
            xml.push_str("</w:p>");
        }
        xml.push_str("</w:body>");
        Ok((xml, count, pairs))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn punctuation_and_unicode() {
        assert_eq!(
            tokens("сумма №12_3  → x"),
            ["сумма", " ", "№", "12_3", "  ", "→", " ", "x"]
        );
        let (lines, count, pairs) = plan("A\r\nБ 2", "A\nБ 3").unwrap();
        assert_eq!(count, 1);
        assert_eq!(pairs[0], ["Б 2", "Б 3"]);
        assert_eq!(
            lines[1].1,
            [
                ("equal", "Б ".into()),
                ("del", "2".into()),
                ("ins", "3".into())
            ]
        );
    }
    #[test]
    fn popular_tokens_extend_matches() {
        let mut v = vec!["x"; 220];
        v[100] = "y";
        assert_eq!(
            Matcher::new(&v, &v).blocks()[0],
            Match {
                a: 0,
                b: 0,
                len: 220
            }
        );
    }
}
