//! Протокол обработчика документов и план конвертации. Процесс, его лимиты и права задаёт сервер.
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

type Value<'py> = Bound<'py, PyAny>;
type Pair = (String, String);
type Conversion = (Option<String>, String, Vec<Vec<String>>);

#[pyfunction]
pub fn document_packet<'py>(
    kind: &str,
    args: &Value<'py>,
    files: Vec<(String, Bound<'py, PyBytes>)>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = args.py();
    let lengths: Vec<_> = files
        .iter()
        .map(|(name, data)| (name, data.as_bytes().len()))
        .collect();
    let header = py
        .import("json")?
        .call_method1("dumps", ((kind, args, &lengths),))?;
    let header = header.extract::<&str>()?.as_bytes();
    let size = lengths
        .iter()
        .try_fold(header.len() + 1, |size, (_, n)| size.checked_add(*n))
        .ok_or_else(|| PyOverflowError::new_err("document size"))?;
    PyBytes::new_with(py, size, |out| {
        out[..header.len()].copy_from_slice(header);
        out[header.len()] = b'\n';
        let mut pos = header.len() + 1;
        for (_, data) in files {
            let bytes = data.as_bytes();
            out[pos..pos + bytes.len()].copy_from_slice(bytes);
            pos += bytes.len();
        }
        Ok(())
    })
}

#[pyfunction]
pub fn document_reply<'py>(
    output: &Bound<'py, PyBytes>,
) -> PyResult<(Value<'py>, Value<'py>, Bound<'py, PyBytes>)> {
    let py = output.py();
    let bytes = output.as_bytes();
    let line =
        memchr::memchr(b'\n', bytes).ok_or_else(|| PyValueError::new_err("document response"))?;
    let header = py
        .import("json")?
        .call_method1("loads", (PyBytes::new(py, &bytes[..line]),))?;
    if header.len()? != 2 {
        return Err(PyValueError::new_err("document response"));
    }
    Ok((
        header.get_item(0)?,
        header.get_item(1)?,
        PyBytes::new(py, &bytes[line + 1..]),
    ))
}

#[pyfunction]
pub fn office_pairs(
    extensions: Vec<String>,
    books: Vec<String>,
    ocr: &Bound<'_, PyDict>,
) -> PyResult<Vec<Pair>> {
    if extensions.len() < 7 || books.is_empty() {
        return Err(PyValueError::new_err("formats"));
    }
    let publications = &books[..books.len() - 1];
    let mut pairs = Vec::new();
    let mut add = |src: &str, dst: &str| pairs.push((src.to_owned(), dst.to_owned()));
    for ext in &extensions {
        add(ext, ".pdf");
    }
    let mut tables = extensions[4..7].to_vec();
    tables.push(".csv".to_owned());
    for group in [
        &extensions[..4],
        tables.as_slice(),
        &extensions[7..],
        books.as_slice(),
    ] {
        for src in group {
            for dst in group {
                if src != dst {
                    add(src, dst);
                }
            }
        }
    }
    for (src, dst) in [
        (".djvu", ".pdf"),
        (".7z", ".tar"),
        (".txt", ".pdf"),
        (".csv", ".pdf"),
    ] {
        add(src, dst);
    }
    for src in publications {
        for dst in [".docx", ".rtf", ".txt"] {
            add(src, dst);
        }
    }
    for src in [".docx", ".odt", ".rtf", ".txt", ".md", ".html"] {
        for dst in publications {
            add(src, dst);
        }
    }
    for src in &extensions {
        add(src, ".html");
    }
    add(".djvu", ".txt");
    for (lang, _) in ocr {
        add(".pdf", lang.extract()?);
    }
    add(".djvu", ".images.pdf");
    Ok(pairs)
}

#[pyfunction]
pub fn office_commands(
    suffix: &str,
    target: &str,
    books: Vec<String>,
    ocr: &Bound<'_, PyDict>,
    paths: (String, String, String, String),
) -> PyResult<Conversion> {
    let (binary, profile, input, temp) = paths;
    let mut rename = None;
    let mut output = target;
    let dest = format!("source{target}");
    let name = format!("source{suffix}");
    let args = |items: &[&str]| items.iter().map(|v| v.to_string()).collect::<Vec<_>>();
    let commands = if suffix == ".pdf" && ocr.contains(target)? {
        rename = Some("input.pdf".to_owned());
        output = ".pdf";
        let lang = ocr.as_any().get_item(target)?;
        vec![args(&[
            "/usr/bin/ocrmypdf",
            "--jobs",
            "1",
            "--skip-text",
            "--rotate-pages",
            "--deskew",
            "--output-type",
            "pdfa-2",
            "-l",
            lang.extract()?,
            "input.pdf",
            "source.pdf",
        ])]
    } else if books.iter().any(|b| b == suffix)
        || books
            .iter()
            .take(books.len().saturating_sub(1))
            .any(|b| b == target)
    {
        if suffix == ".md" {
            rename = Some("source.txt".to_owned());
        }
        vec![args(&[
            "/usr/bin/ebook-convert",
            rename.as_deref().unwrap_or(&name),
            &dest,
        ])]
    } else if suffix == ".7z" {
        vec![args(&[
            "/usr/bin/bsdtar",
            "-cf",
            &dest,
            "--format=pax",
            &format!("@{name}"),
        ])]
    } else if suffix == ".djvu" {
        match target {
            ".txt" => vec![args(&["/usr/bin/djvutxt", &name, &dest])],
            ".images.pdf" => vec![args(&["/usr/bin/ddjvu", "-format=pdf", &name, &dest])],
            _ => vec![
                args(&[
                    "/usr/bin/ddjvu",
                    "-format=tiff",
                    "-quality=80",
                    &name,
                    "scan.tif",
                ]),
                args(&[
                    "/usr/bin/tesseract",
                    "scan.tif",
                    "source",
                    "-l",
                    "rus+eng",
                    "pdf",
                ]),
            ],
        }
    } else {
        let format = target
            .strip_prefix('.')
            .ok_or_else(|| PyValueError::new_err("format"))?;
        vec![args(&[
            &binary,
            &format!("-env:UserInstallation={profile}"),
            "--headless",
            "--norestore",
            "--convert-to",
            format,
            "--outdir",
            &temp,
            &input,
        ])]
    };
    Ok((rename, output.to_owned(), commands))
}
