//! Каталог корзины и «Хранилища». Условия видимости и веса используют одни
//! и те же связи при выдаче, восстановлении и окончательном удалении.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

const TABLES: [&str; 11] = [
    "chats",
    "images",
    "videos",
    "speeches",
    "transcripts",
    "scans",
    "translations",
    "voices",
    "chat_media",
    "knowledge_bases",
    "kb_documents",
];
const ROLLBACK_KEY: &str = "rollback_58_protected_mcp";
const NO_FILES: &str = "SELECT NULL WHERE :id IS NULL";

fn recycle_rollback() -> String {
    let key = ROLLBACK_KEY;
    let guard = "EXISTS (SELECT 1 FROM temp.rollback_58_guard)";
    let mut sql = format!(
        r#"BEGIN;
CREATE TEMP TABLE rollback_58_guard (no_protected_chats INTEGER CHECK (no_protected_chats = 1));
INSERT OR ROLLBACK INTO rollback_58_guard(no_protected_chats) SELECT NOT EXISTS (
    SELECT 1 FROM chats WHERE protected_used = 1 AND deleted IS NULL
);
INSERT OR IGNORE INTO settings(key, value)
    SELECT '{key}', json_group_array(id) FROM mcp_servers
    WHERE protected = 1 AND enabled = 1 AND {guard}
    HAVING count(*) > 0;
UPDATE mcp_servers SET enabled = 0 WHERE protected = 1 AND {guard};
"#
    );
    for table in TABLES {
        sql.push_str(&format!(
            "DELETE FROM {table} WHERE deleted IS NOT NULL AND {guard};\n"
        ));
    }
    sql.push_str("\nDROP TABLE temp.rollback_58_guard;\nCOMMIT;\n");
    sql
}

#[pyfunction]
fn recycle_catalog<'py>(py: Python<'py>, kind: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let result = PyDict::new(py);
    let getter = py.import("operator")?.getattr("itemgetter")?;
    result.set_item(
        "chats",
        kind.call(
            (
                "chats",
                "chat",
                py.import("chat")?.getattr("purge")?,
                getter.call1(("title",))?,
                "SELECT a.media_id FROM attachments a \
        JOIN messages m ON m.id = a.message_id \
        WHERE m.chat_id = :id \
        UNION SELECT media_id FROM chat_media \
        WHERE chat_id = :id \
        AND (deleted IS NULL OR EXISTS (SELECT 1 FROM chats c \
        WHERE c.id = :id \
        AND c.deleted IS NOT NULL))",
            ),
            Some(&obj!(py,"search"=>"chat", "column"=>"title", "fallback"=>"Новый диалог")),
        )?,
    )?;
    result.set_item(
        "chat_media",
        kind.call(
            (
                "chat_media",
                "chat",
                py.import("mcp_files")?.getattr("purge_media")?,
                getter.call1(("name",))?,
                "SELECT media_id FROM chat_media \
        WHERE id = :id",
            ),
            Some(&obj!(py,"live"=>" AND chat_id IN (SELECT id FROM chats WHERE deleted IS NULL)")),
        )?,
    )?;
    result.set_item(
        "images",
        kind.call(
            (
                "images",
                "photo",
                py.import("images")?.getattr("purge")?,
                py.None(),
                "SELECT media_id FROM images \
        WHERE id = :id \
        UNION SELECT source_media_id FROM images \
        WHERE id = :id \
        UNION SELECT mask_media_id FROM images \
        WHERE id = :id",
            ),
            Some(&obj!(py,"search"=>"photo", "column"=>"prompt", "fallback"=>"Картинка")),
        )?,
    )?;
    result.set_item(
        "videos",
        kind.call(
            (
                "videos",
                "video",
                py.import("videos")?.getattr("purge")?,
                py.None(),
                "SELECT media_id FROM videos \
        WHERE id = :id \
        UNION SELECT source_media_id FROM videos \
        WHERE id = :id",
            ),
            Some(&obj!(py,"search"=>"video", "column"=>"prompt", "fallback"=>"Ролик")),
        )?,
    )?;
    result.set_item(
        "mcp_photo_trash",
        kind.call(
            (
                "mcp_photo_trash",
                "photo",
                py.import("mcp_sections")?.getattr("purge_gallery")?,
                py.None(),
                "SELECT media_id FROM mcp_gallery_trash \
        WHERE id = :id \
        UNION SELECT source_media_id FROM mcp_gallery_trash \
        WHERE id = :id \
        UNION SELECT json_extract(j.result, '$.photo.mask_media_id') FROM mcp_gallery_trash g \
        JOIN mcp_section_jobs j ON j.id = g.mcp_job_id \
        WHERE g.id = :id",
            ),
            Some(&obj!(py,"column"=>"prompt", "fallback"=>"Картинка")),
        )?,
    )?;
    result.set_item(
        "mcp_video_trash",
        kind.call(
            (
                "mcp_video_trash",
                "video",
                py.import("mcp_sections")?.getattr("purge_gallery")?,
                py.None(),
                "SELECT media_id FROM mcp_gallery_trash \
        WHERE id = :id \
        UNION SELECT source_media_id FROM mcp_gallery_trash \
        WHERE id = :id",
            ),
            Some(&obj!(py,"column"=>"prompt", "fallback"=>"Ролик")),
        )?,
    )?;
    result.set_item("speeches", kind.call(("speeches","speech",py.import("speeches")?.getattr("purge")?,py.None(),
        "SELECT media_id FROM speeches \
        WHERE id = :id"),Some(&obj!(py,"search"=>"speech", "group"=>"chat_id", "column"=>"text", "fallback"=>"Озвучка")))?)?;
    result.set_item(
        "transcripts",
        kind.call(
            (
                "transcripts",
                "transcribe",
                py.import("transcripts")?.getattr("purge")?,
                py.None(),
                "SELECT source_media_id FROM transcripts \
        WHERE id = :id \
        UNION SELECT result_media_id FROM transcripts \
        WHERE id = :id \
        UNION SELECT listen_media_id FROM transcripts \
        WHERE id = :id \
        UNION SELECT media_id FROM transcript_files \
        WHERE transcript_id = :id",
            ),
            Some(&obj!(py,"search"=>"transcribe", "fallback"=>"Запись")),
        )?,
    )?;
    result.set_item("scans", kind.call(("scans","ocr",py.import("ocr")?.getattr("purge")?,py.None(),
        "SELECT source_media_id FROM scans \
        WHERE id = :id \
        UNION SELECT media_id FROM scan_pages \
        WHERE scan_id = :id"),Some(&obj!(py,"search"=>"ocr", "fallback"=>"Документ", "part"=>py.import("translate")?.getattr("SCAN_WITH")?)))?)?;
    result.set_item("translations", kind.call(("translations","translate",py.import("translate")?.getattr("purge")?,py.None(),
        "SELECT source_media_id FROM translations \
        WHERE id = :id \
        UNION SELECT p.media_id FROM scan_pages p \
        JOIN scans s ON s.id = p.scan_id \
        JOIN translations x ON x.scan_id = s.id \
        WHERE x.id = :id \
        AND s.deleted IS NOT NULL \
        AND s.trashed_with_translation = 1 \
        AND x.id = (SELECT a.id FROM translations a \
        WHERE a.scan_id = s.id \
        AND a.deleted IS NOT NULL \
        ORDER BY a.deleted DESC, a.id LIMIT 1)"),Some(&obj!(py,"search"=>"translate", "fallback"=>"Перевод", "restoring"=>py.import("translate")?.getattr("restoring")?)))?)?;
    result.set_item(
        "voices",
        kind.call(
            (
                "voices",
                "speech",
                py.import("voices")?.getattr("purge")?,
                py.None(),
                "SELECT media_id FROM voices \
        WHERE id = :id \
        UNION SELECT s.media_id FROM voice_sample_items s \
        JOIN voices v ON v.id = s.voice_id \
        WHERE s.voice_id = :id \
        AND (s.deleted IS NULL OR v.deleted IS NOT NULL)",
            ),
            Some(&obj!(py,"fallback"=>"Голос")),
        )?,
    )?;
    result.set_item("voice_samples", kind.call(("voice_sample_items","speech",py.import("voices")?.getattr("purge_sample")?,py.import("voices")?.getattr("sample_title")?,
        "SELECT media_id FROM voice_samples \
        WHERE id = :id"),Some(&obj!(py,"column"=>"voice_id", "live"=>" AND voice_id IN (SELECT id FROM voices WHERE deleted IS NULL)", "restoring"=>py.import("voices")?.getattr("restoring")?)))?)?;
    result.set_item(
        "knowledge_bases",
        kind.call(
            (
                "knowledge_bases",
                "chat",
                py.import("knowledge")?.getattr("purge_base")?,
                py.None(),
                NO_FILES,
            ),
            Some(&obj!(py,"fallback"=>"База знаний")),
        )?,
    )?;
    result.set_item("kb_documents", kind.call(("kb_documents","chat",py.import("knowledge")?.getattr("purge_document")?,py.None(),
        NO_FILES),Some(&obj!(py,"live"=>" AND (kb_id IS NULL OR kb_id IN (SELECT id FROM knowledge_bases WHERE deleted IS NULL))", "fallback"=>"Документ")))?)?;
    Ok(result)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let py = m.py();
    m.add("RECYCLE_ROLLBACK_KEY", ROLLBACK_KEY)?;
    m.add("RECYCLE_TABLES", PyTuple::new(py, TABLES)?)?;
    m.add("RECYCLE_FAILED", obj!(py,
    "images"=>"state IN ('error', 'cancelled') \
        AND media_id IS NULL",
    "videos"=>"state IN ('failed', 'cancelled') \
        AND media_id IS NULL",
    "speeches"=>"state IN ('error', 'cancelled') \
        AND media_id IS NULL \
        AND previous_media_id IS NULL",
    "transcripts"=>"state IN ('error', 'cancelled') \
        AND result_media_id IS NULL \
        AND legacy_result IS NULL \
        AND (NOT EXISTS (SELECT 1 FROM media WHERE id = transcripts.source_media_id) \
        OR EXISTS (SELECT 1 FROM transcripts o WHERE o.source_media_id = transcripts.source_media_id \
        AND o.id != transcripts.id \
        AND o.deleted IS NULL \
        AND o.state NOT IN ('error', 'cancelled')))",
    "scans"=>"state IN ('error', 'cancelled') \
        AND NOT EXISTS (SELECT 1 FROM scan_pages WHERE scan_id = scans.id \
        AND state IN ('done', 'layer'))",
    "translations"=>"state IN ('error', 'cancelled') \
        AND done_parts = 0 \
        AND NOT EXISTS (SELECT 1 FROM scan_pages WHERE scan_id = translations.scan_id \
        AND state IN ('done', 'layer'))",
))?;
    m.add("RECYCLE_ROLLBACK", recycle_rollback())?;
    m.add_function(wrap_pyfunction!(recycle_catalog, m)?)?;
    Ok(())
}
