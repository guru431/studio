//! Точные суммы видимых таблиц чата. Формат ограничен 24 целыми и 12 дробными цифрами.
//! Целая часть накапливается отдельно, чтобы не переполнять i128 при суммировании строк.
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString, PyTuple};
use std::collections::{BTreeSet, HashMap, HashSet};

const BAD_COLUMNS: &str = "Проверьте имена столбцов, группы и условия отбора.";
const BAD_NUMBER: &str = "В выбранном столбце есть значение, которое нельзя точно сложить.";
const UNIT: i64 = 1_000_000_000_000;

#[derive(Default, Copy, Clone)]
struct Amount {
    whole: i128,
    fraction: i64,
    places: usize,
}

impl Amount {
    fn parse(value: &str, subtract: bool) -> PyResult<Self> {
        Self::parse_amount(value, subtract, 24)
    }

    fn parse_amount(value: &str, subtract: bool, digits: usize) -> PyResult<Self> {
        let s = trim(value);
        let unsigned = s.strip_prefix(['+', '-']).unwrap_or(s);
        let (integer, decimal) = unsigned.split_once('.').unwrap_or((unsigned, ""));
        if integer.len() > digits
            || decimal.len() > 12
            || unsigned.ends_with('.')
            || unsigned.is_empty()
            || !integer
                .bytes()
                .chain(decimal.bytes())
                .all(|b| b.is_ascii_digit())
        {
            return Err(PyValueError::new_err(BAD_NUMBER));
        }
        let sign: i64 = if s.starts_with('-') ^ subtract { -1 } else { 1 };
        let places = decimal.len();
        let whole = integer.parse::<i128>().unwrap_or_default() * i128::from(sign);
        let fraction =
            decimal.parse::<i64>().unwrap_or_default() * 10_i64.pow(12 - places as u32) * sign;
        Ok(Self {
            whole,
            fraction,
            places,
        })
    }

    fn add(&mut self, other: Self) -> PyResult<()> {
        let fraction = self.fraction + other.fraction;
        self.whole = self
            .whole
            .checked_add(other.whole)
            .and_then(|n| n.checked_add(i128::from(fraction.div_euclid(UNIT))))
            .ok_or_else(|| PyValueError::new_err(BAD_NUMBER))?;
        self.fraction = fraction.rem_euclid(UNIT);
        self.places = self.places.max(other.places);
        Ok(())
    }

    fn formatted(self) -> String {
        let sign = if self.whole < 0 { "-" } else { "" };
        let (whole, frac) = if self.whole < 0 && self.fraction != 0 {
            (self.whole.unsigned_abs() - 1, UNIT - self.fraction)
        } else {
            (self.whole.unsigned_abs(), self.fraction)
        };
        if self.places == 0 {
            return format!("{sign}{whole}");
        }
        format!("{sign}{whole}.{}", &format!("{frac:012}")[..self.places])
    }
}

#[derive(Default)]
struct Totals {
    index: HashMap<Vec<String>, usize>,
    groups: Vec<(Vec<String>, Amount)>,
    matched: usize,
    total: Amount,
}
impl Totals {
    fn add(&mut self, key: Vec<String>, text: &str, subtract: bool) -> PyResult<()> {
        let amount = Amount::parse(text, subtract)?;
        let pos = *self.index.entry(key.clone()).or_insert_with(|| {
            self.groups.push((key, Amount::default()));
            self.groups.len() - 1
        });
        if pos >= 100 {
            return Err(PyValueError::new_err(
                "Уточните фильтр: получилось больше 100 групп.",
            ));
        }
        self.groups[pos].1.add(amount)?;
        self.total.add(amount)?;
        self.matched += 1;
        Ok(())
    }
}

type Filter = HashMap<String, String>;
#[pyfunction]
pub fn subtotals<'py>(
    py: Python<'py>,
    rows: &Bound<'py, PyAny>,
    header: Vec<String>,
    column: &str,
    groups: Vec<String>,
    include: Filter,
    subtract: Option<Filter>,
) -> PyResult<(usize, Bound<'py, PyList>, String)> {
    let positions: HashMap<_, _> = header
        .iter()
        .enumerate()
        .map(|(i, k)| (k.as_str(), i))
        .collect();
    let index = |k: &str| {
        positions
            .get(k)
            .copied()
            .ok_or_else(|| PyValueError::new_err(BAD_COLUMNS))
    };
    let measure = index(column)?;
    let by = groups
        .iter()
        .map(|s| index(s))
        .collect::<PyResult<Vec<_>>>()?;
    let fields = |f: Filter| {
        f.into_iter()
            .map(|(k, v)| Ok((index(&k)?, v)))
            .collect::<PyResult<Vec<_>>>()
    };
    let include = fields(include)?;
    let exclude = subtract.map(fields).transpose()?;
    let mut totals = Totals::default();
    for row in rows.try_iter()? {
        let row = row?.extract::<Vec<String>>()?;
        if row.is_empty() {
            continue;
        }
        if row.len() != header.len() {
            return Err(PyValueError::new_err(
                "В исходной таблице строка другой ширины.",
            ));
        }
        let matches = |filter: &Vec<(usize, String)>| filter.iter().all(|(i, v)| &row[*i] == v);
        let add = matches(&include);
        let deduct = exclude.as_ref().is_some_and(matches);
        if add && deduct {
            return Err(PyValueError::new_err(BAD_COLUMNS));
        }
        if add || deduct {
            totals.add(
                by.iter().map(|&i| row[i].clone()).collect(),
                &row[measure],
                deduct,
            )?;
        }
    }
    let items = PyList::empty(py);
    for (key, amount) in totals.groups {
        let group = PyDict::new(py);
        group.set_item("key", PyTuple::new(py, key)?)?;
        group.set_item("sum", amount.formatted())?;
        items.append(group)?;
    }
    Ok((totals.matched, items, totals.total.formatted()))
}

fn invalid() -> PyErr {
    PyValueError::new_err(())
}

type Row<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn subtotal_report<'py>(
    reader: &Bound<'py, PyAny>,
    header: Vec<String>,
    column: &Bound<'py, PyAny>,
    groups: &Bound<'py, PyAny>,
    include: &Bound<'py, PyAny>,
    subtract: &Bound<'py, PyAny>,
) -> PyResult<Row<'py>> {
    let bad = || PyValueError::new_err(BAD_COLUMNS);
    let valid_filter = |v: &Bound<'_, PyAny>| {
        v.cast::<PyDict>()
            .ok()
            .and_then(|d| d.extract::<Filter>().ok())
            .ok_or_else(bad)
    };
    let by = groups
        .cast::<PyList>()
        .ok()
        .and_then(|v| v.extract::<Vec<String>>().ok())
        .ok_or_else(bad)?;
    let measure = column.extract::<&str>().map_err(|_| bad())?;
    if header.is_empty()
        || header.iter().collect::<HashSet<_>>().len() != header.len()
        || by.len() > 4
        || by.iter().collect::<HashSet<_>>().len() != by.len()
    {
        return Err(bad());
    }
    let add = valid_filter(include)?;
    let deduct = if subtract.is_none() {
        None
    } else {
        let filter = valid_filter(subtract)?;
        if add.is_empty() || filter.is_empty() {
            return Err(bad());
        }
        Some(filter)
    };
    let py = reader.py();
    let (count, items, total) = subtotals(py, reader, header, measure, by, add, deduct)?;
    let out = obj!(py, "column" => column, "group_by" => groups, "where" => include);
    if !subtract.is_none() {
        out.set_item("subtract", subtract)?;
    }
    out.set_item("matched_rows", count)?;
    out.set_item("groups", items)?;
    out.set_item("total", total)?;
    Ok(out)
}

#[pyfunction]
pub fn strict_records<'py>(rows: &Bound<'py, PyList>) -> PyResult<Bound<'py, PyList>> {
    let result = PyList::empty(rows.py());
    for row in rows {
        let row = row.cast::<PyDict>().map_err(|_| invalid())?;
        if row.is_empty() {
            return Err(invalid());
        }
        let out = PyDict::new(rows.py());
        for (k, v) in row {
            if k.is_none()
                || !(v.is_exact_instance_of::<PyInt>() || v.is_exact_instance_of::<PyString>())
            {
                return Err(invalid());
            }
            out.set_item(k, v.str()?)?;
        }
        result.append(out)?;
    }
    Ok(result)
}

#[pyfunction]
pub fn group_difference<'py>(
    groups: &Row<'py>,
    expected: &Bound<'py, PyAny>,
) -> PyResult<Option<Row<'py>>> {
    let Ok(expected) = expected.cast::<PyDict>() else {
        return Ok(None);
    };
    let mut totals = std::collections::BTreeMap::<String, Amount>::new();
    for (name, value) in groups {
        // Сумма нескольких строк может иметь больше цифр, чем каждая из них.
        let mut amount = Amount::default();
        amount.add(Amount::parse_amount(value.extract()?, false, 38)?)?;
        totals.insert(name.extract()?, amount);
    }
    for (name, value) in expected {
        let s = value.str()?;
        let Ok(text) = s.to_str() else {
            return Ok(None);
        };
        if trim(text) != text {
            return Ok(None);
        }
        let Ok(amount) = Amount::parse(text, true) else {
            return Ok(None);
        };
        totals.entry(name.extract()?).or_default().add(amount)?;
    }
    let out = PyDict::new(groups.py());
    for (name, total) in totals {
        out.set_item(name, total.formatted())?;
    }
    Ok(Some(out))
}

fn cell(row: &Row<'_>, column: &str) -> PyResult<String> {
    row.get_item(column)?.ok_or_else(invalid)?.extract()
}

fn report<'py>(
    py: Python<'py>,
    items: &[Row<'py>],
    key: &str,
    column: &str,
    group: &str,
    filter: &Filter,
) -> PyResult<(Row<'py>, BTreeSet<String>)> {
    let mut ids = BTreeSet::new();
    let mut totals = Totals::default();
    'row: for row in items {
        for (k, v) in filter {
            if cell(row, k)? != *v {
                continue 'row;
            }
        }
        ids.insert(cell(row, key)?);
        totals.add(vec![cell(row, group)?], &cell(row, column)?, false)?;
    }
    let sums = PyDict::new(py);
    for (names, amount) in totals.groups {
        sums.set_item(&names[0], amount.formatted())?;
    }
    let result = PyDict::new(py);
    result.set_item("groups", sums)?;
    result.set_item("total", totals.total.formatted())?;
    result.set_item("matched_rows", totals.matched)?;
    result.set_item("total_rows", items.len())?;
    Ok((result, ids))
}

#[pyfunction]
pub fn audit_rows<'py>(
    py: Python<'py>,
    rows: Vec<Row<'py>>,
    updates: Vec<Row<'py>>,
    key: &str,
    column: &str,
    group: &str,
    filter: Filter,
) -> PyResult<Row<'py>> {
    let header = rows.first().ok_or_else(invalid)?;
    let valid = |row: &Row<'py>| -> PyResult<String> {
        for name in row.keys().iter() {
            if !header.contains(name)? {
                return Err(invalid());
            }
        }
        let id = cell(row, key)?;
        if id.is_empty() {
            return Err(invalid());
        }
        Ok(id)
    };
    let mut by_key = HashMap::new();
    let mut duplicates = BTreeSet::new();
    let mut unmatched = vec![];
    let mut seen = HashSet::new();
    let mut after = rows.clone();
    for (i, row) in rows.iter().enumerate() {
        if row.len() != header.len() {
            return Err(invalid());
        }
        let id = valid(row)?;
        if by_key.insert(id.clone(), i).is_some() {
            duplicates.insert(id);
        }
    }
    let changes = PyList::empty(py);
    for update in updates {
        let id = valid(&update)?;
        if !seen.insert(id.clone()) {
            duplicates.insert(id.clone());
        }
        if let Some(&i) = by_key.get(&id) {
            if duplicates.contains(&id) {
                continue;
            }
            let edited = rows[i].copy()?;
            edited.update(update.as_mapping())?;
            let change = PyDict::new(py);
            change.set_item("id", id)?;
            change.set_item("before", &rows[i])?;
            change.set_item("after", &edited)?;
            changes.append(change)?;
            after[i] = edited;
        } else {
            unmatched.push(id);
        }
    }
    let result = PyDict::new(py);
    result.set_item("changes", changes)?;
    result.set_item("duplicates", PyList::new(py, &duplicates)?)?;
    result.set_item("unmatched", &unmatched)?;
    if !duplicates.is_empty() || !unmatched.is_empty() {
        return Ok(result);
    }
    let (a, before_ids) = report(py, &rows, key, column, group, &filter)?;
    let (b, after_ids) = report(py, &after, key, column, group, &filter)?;
    let selection = PyDict::new(py);
    selection.set_item(
        "added",
        after_ids.difference(&before_ids).collect::<Vec<_>>(),
    )?;
    selection.set_item(
        "removed",
        before_ids.difference(&after_ids).collect::<Vec<_>>(),
    )?;
    result.set_item("before", a)?;
    result.set_item("after", b)?;
    result.set_item("selection", selection)?;
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn subtotal_keeps_scale_and_carries_across_zero() {
        let mut n = Amount::default();
        for (s, minus, expected) in [
            (".09", true, "-0.09"),
            ("-1.910", false, "-2.000"),
            ("2", false, "0.000"),
            ("-.04", true, "0.040"),
        ] {
            n.add(Amount::parse(s, minus).unwrap()).unwrap();
            assert_eq!(n.formatted(), expected);
        }
    }
}
