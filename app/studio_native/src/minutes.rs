//! Общие цитаты и заголовки для протокола DOCX и Markdown.
use pyo3::prelude::*;
use std::fmt::Write;

type Sections = Vec<(String, Vec<String>)>;

#[pyfunction]
pub fn minutes_plan(
    title: &str,
    headings: Vec<String>,
    quotes: Vec<Vec<String>>,
) -> (String, Sections, String) {
    let intro = "Выдержки из исходного текста. Проверьте полноту и смысл по оригиналу.";
    let mut md = format!("# {title}\n\n{intro}\n");
    let mut sections = Vec::new();
    for (heading, mut lines) in headings.into_iter().zip(quotes) {
        let _ = writeln!(md, "\n## {heading}\n");
        if lines.is_empty() {
            lines.push("Подходящие фрагменты не найдены.".into());
        }
        for line in &mut lines {
            line.retain(
                |c| !matches!(c,'\0'..='\x08'|'\x0b'|'\x0c'|'\x0e'..='\x1f'|'\u{fffe}'|'\u{ffff}'),
            );
            let _ = writeln!(md, "- {line}");
        }
        sections.push((heading, lines));
    }
    (intro.into(), sections, md)
}
