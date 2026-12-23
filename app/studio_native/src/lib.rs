//! Вычисления сервера Studio. Ввод-вывод и доступ остаются у вызывающей стороны.
#![forbid(unsafe_code)]
use pyo3::prelude::*;
mod chat;
mod knowledge;
mod mcp;
mod ocr;
mod records;
mod tables;
mod text;
mod wire;

#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge::pack, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge::nearest, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge::fuse, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge::chunks, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge::fts_query, m)?)?;
    m.add_function(wrap_pyfunction!(text::split_translation, m)?)?;
    m.add_function(wrap_pyfunction!(text::translation_tail, m)?)?;
    m.add_function(wrap_pyfunction!(text::repeats, m)?)?;
    m.add_function(wrap_pyfunction!(text::glossary_indices, m)?)?;
    m.add_function(wrap_pyfunction!(text::numbered, m)?)?;
    m.add_function(wrap_pyfunction!(text::parse_numbered, m)?)?;
    m.add_function(wrap_pyfunction!(ocr::garbled_chars, m)?)?;
    m.add_function(wrap_pyfunction!(ocr::repeated, m)?)?;
    m.add_function(wrap_pyfunction!(ocr::alnum_count, m)?)?;
    m.add_function(wrap_pyfunction!(ocr::preserves_lines, m)?)?;
    m.add_function(wrap_pyfunction!(ocr::suspect_words, m)?)?;
    m.add_function(wrap_pyfunction!(ocr::reconcile, m)?)?;
    m.add_function(wrap_pyfunction!(ocr::correct_heading, m)?)?;
    m.add_function(wrap_pyfunction!(records::dated, m)?)?;
    m.add_function(wrap_pyfunction!(records::table_day, m)?)?;
    m.add_function(wrap_pyfunction!(records::record_dates, m)?)?;
    m.add_function(wrap_pyfunction!(records::record_hits, m)?)?;
    m.add_function(wrap_pyfunction!(tables::sheet_rows, m)?)?;
    m.add_function(wrap_pyfunction!(tables::filter_rows, m)?)?;
    m.add_function(wrap_pyfunction!(tables::groups, m)?)?;
    m.add_function(wrap_pyfunction!(chat::message_size, m)?)?;
    m.add_function(wrap_pyfunction!(chat::summary_transcript, m)?)?;
    m.add_function(wrap_pyfunction!(chat::text_parts, m)?)?;
    m.add_function(wrap_pyfunction!(wire::frame_within_budget, m)?)?;
    m.add_function(wrap_pyfunction!(wire::mp3_offset, m)?)?;
    m.add_function(wrap_pyfunction!(wire::mp3_header, m)?)?;
    m.add_function(wrap_pyfunction!(mcp::rpc_json, m)?)?;
    m.add_function(wrap_pyfunction!(mcp::json_head, m)?)?;
    m.add_class::<mcp::Events>()?;
    m.add("API", 1)
}
