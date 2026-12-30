//! Схемы встроенных инструментов. Пределы совпадают с проверкой ответов модели.
//! Порядок полей влияет на запрос и расчёт размера контекста.
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

type Dict<'py> = Bound<'py, PyDict>;

fn schema<'py>(
    py: Python<'py>,
    name: &str,
    description: &str,
    props: Dict<'py>,
    required: &[&str],
) -> PyResult<Dict<'py>> {
    let params = obj!(py, "type" => "object", "properties" => props, "required" => required);
    let function = obj!(py, "name" => name, "description" => description, "parameters" => params);
    Ok(obj!(py, "type" => "function", "function" => function))
}

#[pyfunction]
fn chat_table_schema(py: Python<'_>) -> PyResult<Dict<'_>> {
    let spec = schema(
        py,
        "sum_table",
        "Compute exact subtotals from an uploaded CSV or TSV visible in this chat. Pass group_by as an array of column names. For a net total, use where for rows to add and subtract for rows to deduct. Both filters use exact matches. With subtract, other statuses are excluded. An an unfiltered total includes every data row.",
        obj!(py,
            "filename" => obj!(py, "type" => "string"),
            "column" => obj!(py, "type" => "string"),
            "group_by" => obj!(py, "type" => "array", "items" => obj!(py, "type" => "string"), "maxItems" => 4),
            "where" => obj!(py, "type" => "object", "additionalProperties" => obj!(py, "type" => "string")),
            "subtract" => obj!(py,
                "type" => "object",
                "additionalProperties" => obj!(py, "type" => "string"),
                "description" => "Exact-match rows to deduct from the rows selected by where.",
            ),
        ),
        &["filename", "column"],
    )?;
    spec.as_any()
        .get_item("function")?
        .get_item("parameters")?
        .set_item("additionalProperties", false)?;
    Ok(spec)
}

#[pyfunction]
fn chat_project_schemas(py: Python<'_>) -> PyResult<(Bound<'_, PyList>, Bound<'_, PySet>)> {
    let name = obj!(py, "type" => "string", "maxLength" => 180);
    let path = obj!(py, "type" => "string", "maxLength" => 2048);
    let row = obj!(py, "type" => "integer", "minimum" => 1, "maximum" => 25);
    let specs = [
        schema(
            py,
            "list_files",
            "Показать до 300 своих файлов этого проекта, рекурсивно. path — папка, mask — например *.pdf.",
            obj!(py, "path" => &path, "mask" => &name),
            &[],
        )?,
        schema(
            py,
            "write_text_file",
            "Записать точный текст в новый TXT. append_to — путь к TXT, к копии которого добавить текст.",
            obj!(py, "filename" => &name, "text" => obj!(py, "type" => "string"), "append_to" => &path),
            &["filename", "text"],
        )?,
        schema(
            py,
            "pack_archive",
            "Собрать ZIP из указанных путей файлов и папок проекта, сохранить в результатах.",
            obj!(py,
                "filename" => &name,
                "paths" => obj!(py, "type" => "array", "items" => &path, "minItems" => 1, "maxItems" => 300),
            ),
            &["filename", "paths"],
        )?,
        schema(
            py,
            "kb_file",
            "Приложить оригинал документа базы знаний по id, указанному пользователем.",
            obj!(py, "document_id" => obj!(py, "type" => "string")),
            &["document_id"],
        )?,
        schema(
            py,
            "torrent_file",
            "Вложить общедоступный .torrent или показать magnet. Код поиска и номер задаёт пользователь.",
            obj!(py, "search_id" => obj!(py, "type" => "string"), "row" => &row),
            &["search_id", "row"],
        )?,
        schema(
            py,
            "book_file",
            "Вложить книгу по коду и номеру из разрешённой выдачи библиотеки.",
            obj!(py, "search_id" => obj!(py, "type" => "string"), "row" => &row),
            &["search_id", "row"],
        )?,
        schema(
            py,
            "list_jobs",
            "Вывести статусы и время последних заданий пользователя.",
            obj!(py, "limit" => obj!(py, "type" => "integer", "minimum" => 1, "maximum" => 50)),
            &[],
        )?,
        schema(
            py,
            "job_status",
            "Проверить состояние задания пользователя по id.",
            obj!(py, "id" => &name),
            &["id"],
        )?,
    ];
    let names = PySet::empty(py)?;
    for item in &specs {
        names.add(item.as_any().get_item("function")?.get_item("name")?)?;
    }
    Ok((PyList::new(py, specs)?, names))
}

#[pyfunction]
fn chat_builtin_schemas<'py>(
    py: Python<'py>,
    questions: (usize, usize, usize),
    todo: (usize, usize, Vec<String>),
    memory: usize,
    query: usize,
    part: (usize, usize),
    commands: &Obj<'py>,
) -> PyResult<(Bound<'py, PyList>, Dict<'py>)> {
    let (question, choices, choice) = questions;
    let (tasks, text, statuses) = todo;
    let (title, assignment) = part;
    let kinds = PyDict::new(py);
    let specs = PyList::empty(py);
    for (kind, spec) in [
        (
            "ask",
            schema(
                py,
                "ask_user",
                "Спросить пользователя и дождаться ответа. Вызывай, когда нужен выбор или сведения, которые знает только пользователь; если ответ — один из немногих, дай короткие варианты.",
                obj!(py,
                    "question" => obj!(py, "type" => "string", "maxLength" => question, "description" => "вопрос на языке пользователя"),
                    "options" => obj!(py,
                        "type" => "array",
                        "maxItems" => choices,
                        "items" => obj!(py, "type" => "string", "maxLength" => choice),
                        "description" => "варианты ответа — кнопки",
                    ),
                    "allow_text" => obj!(py, "type" => "boolean", "default" => true, "description" => "можно ли ответить своим текстом"),
                ),
                &["question"],
            )?,
        ),
        (
            "todo",
            schema(
                py,
                "todo_write",
                "Показать пользователю план многошаговой работы и отмечать ход: вызывай в начале такой работы и после каждого шага, каждый раз со всем списком. Простым вопросам план не нужен.",
                obj!(py, "items" => obj!(py,
                    "type" => "array",
                    "maxItems" => tasks,
                    "items" => obj!(py,
                        "type" => "object",
                        "properties" => obj!(py,
                            "text" => obj!(py, "type" => "string", "maxLength" => text, "description" => "шаг на языке пользователя"),
                            "status" => obj!(py, "type" => "string", "enum" => statuses),
                        ),
                        "required" => vec!["text", "status"],
                    ),
                )),
                &["items"],
            )?,
        ),
        (
            "memory",
            schema(
                py,
                "memory_save",
                "Запомнить о пользователе устойчивый факт или предпочтение на будущие диалоги (имя, язык, стиль ответов, постоянные обстоятельства). Не записывай разовое, секреты, пароли и чужие данные.",
                obj!(py, "text" => obj!(py, "type" => "string", "maxLength" => memory, "description" => "одна короткая запись")),
                &["text"],
            )?,
        ),
        (
            "memory",
            schema(
                py,
                "memory_forget",
                "Удалить сохранённую запись из памяти этого диалога. Вызывай только если нужный факт есть в блоке памяти системного сообщения. Сообщения диалога хранятся отдельно.",
                obj!(py, "id" => obj!(py, "type" => "string", "description" => "точный номер из квадратных скобок в строке нужной записи")),
                &["id"],
            )?,
        ),
        (
            "knowledge",
            schema(
                py,
                "knowledge_search",
                "Найти куски документов в базах знаний пользователя и в больших документах этого диалога. Вызывай, когда ответ может быть в документах; запрос — своими словами о сути.",
                obj!(py,
                    "query" => obj!(py, "type" => "string", "maxLength" => query, "description" => "что искать"),
                    "document_id" => obj!(py, "type" => "string", "description" => "Для чтения части документа из найденного источника."),
                    "part" => obj!(py, "type" => "integer", "minimum" => 1),
                    "kind" => obj!(py, "type" => "string", "description" => "Расширение файла"),
                    "source" => obj!(py, "type" => "string", "description" => "Часть имени документа"),
                    "start" => obj!(py, "type" => "string", "format" => "date"),
                    "end" => obj!(py, "type" => "string", "format" => "date"),
                    "recent" => obj!(py, "type" => "boolean"),
                    "limit" => obj!(py, "type" => "integer", "minimum" => 1, "maximum" => 30),
                    "kb_ids" => obj!(py,
                        "type" => "array",
                        "maxItems" => 16,
                        "items" => obj!(py, "type" => "string"),
                        "description" => "id баз знаний; без него — базы диалога",
                    ),
                ),
                &["query"],
            )?,
        ),
        (
            "part",
            schema(
                py,
                "run_part",
                "Выполнить одну часть большой задачи отдельным запросом с чистым контекстом: он видит только задание части и итоги прежних частей этого ответа, но не переписку. Пиши задание полностью и самодостаточно; вызывай по одной части за раз и жди её итога.",
                obj!(py,
                    "title" => obj!(py, "type" => "string", "maxLength" => title, "description" => "короткое название части"),
                    "task" => obj!(py,
                        "type" => "string",
                        "maxLength" => assignment,
                        "description" => "задание части целиком: что сделать и что вернуть итогом",
                    ),
                ),
                &["title", "task"],
            )?,
        ),
    ] {
        kinds.set_item(spec.as_any().get_item("function")?.get_item("name")?, kind)?;
        specs.append(spec)?;
    }
    kinds.set_item("create_document", "document")?;
    kinds.set_item("sum_table", "table")?;
    for name in commands.try_iter()? {
        kinds.set_item(name?, "document")?;
    }
    Ok((specs, kinds))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_table_schema, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_schemas, m)?)?;
    m.add_function(wrap_pyfunction!(chat_builtin_schemas, m)?)?;
    Ok(())
}
