//! Построение запросов МТС. Доступ, токен, транспорт и повторная проверка — на сервере.
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type Request<'py> = (String, Dict<'py>, Option<Value<'py>>);

#[pyfunction]
pub fn mts_lookup<'py>(
    codes: &Dict<'py>,
    query: &Bound<'py, PyString>,
    country: bool,
) -> PyResult<Dict<'py>> {
    let found = PyDict::new(codes.py());
    let folded = query.call_method0("casefold")?;
    let text = trim(folded.extract()?);
    for (key, value) in codes {
        let keep = if country {
            key.call_method0("casefold")?.contains(text)?
                || value.call_method0("casefold")?.eq(text)?
        } else {
            text.is_empty() || key.str()?.eq(text)
        };
        if keep {
            found.set_item(key, value)?;
        }
    }
    Ok(found)
}

fn digits(s: &str) -> bool {
    s.bytes().all(|c| c.is_ascii_digit())
}

#[pyfunction]
pub fn mts_numbers(n: &str, account: bool, limit: usize) -> PyResult<Vec<&str>> {
    static SEP: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[,;\s\x1c-\x1f]+").unwrap());
    let mut seen = HashSet::new();
    let mut items = Vec::new();
    for item in SEP.split(n) {
        if !seen.insert(item) {
            continue;
        }
        let valid = if account {
            item.len() == 12
        } else {
            item.len() == 11 && item.starts_with('7')
        };
        if !valid || !digits(item) || items.len() == limit {
            return Err(PyValueError::new_err(format!(
                "Проверьте список номеров, максимум {limit}"
            )));
        }
        items.push(item);
    }
    Ok(items)
}

fn structure(field: &str, n: &str) -> bool {
    match field {
        "inn" => matches!(n.len(), 10 | 12) && digits(n),
        "account" => n.len() == 12 && digits(n),
        "sim" => (18..=22).contains(&n.len()) && digits(n),
        "msisdn" => n.len() == 11 && n.starts_with('7') && digits(n),
        "contract" => {
            (1..=50).contains(&n.chars().count())
                && n.chars().all(|c| {
                    c.is_ascii_alphanumeric() || matches!(c, 'А'..='я' | '.' | '/' | '_' | '-')
                })
        }
        _ => false,
    }
}

fn status<'py>(
    action: &str,
    n: &str,
    q: &Value<'py>,
    period: &Value<'py>,
) -> PyResult<Request<'py>> {
    let py = q.py();
    let query = q.getattr("query")?.extract::<String>()?;
    let params = PyDict::new(py);
    if action != "requests"
        && (!(1..=80).contains(&query.len())
            || !query
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'-'))
    {
        return Err(PyValueError::new_err("Проверьте EventID или messageId"));
    }
    if action == "operation" {
        return Ok((
            "Operations/GetStatus".into(),
            params,
            Some(obj!(py,"eventId"=>query).into_any()),
        ));
    }
    if action == "personal-status" {
        let body = obj!(py, "request"=>obj!(py,"Body"=>obj!(py,"SourceTypeCode"=>"MTSBusinessAPI","MessageId"=>query)),
            "SubscriberInformation"=>obj!(py,"SubscriberName"=>"MobileAPI","OperatorType"=>"MTSBusinessAPI"));
        return Ok((
            "Operations/GetOperationResult".into(),
            params,
            Some(body.into_any()),
        ));
    }
    let by_id = action == "status";
    let chars = PyList::empty(py);
    if !by_id {
        chars.append(obj!(py,"name"=>"MSISDN","value"=>mts_numbers(n,false,1)?[0]))?;
    }
    let mut party = vec![obj!(py,"characteristic"=>chars)];
    if action != "requests" {
        party.push(obj!(py,"id"=>query));
    }
    let body = obj!(py,"relatedParty"=>party);
    let mut start = q.getattr("start")?;
    let mut end = q.getattr("end")?;
    if by_id || !start.is_none() || !end.is_none() {
        if start.is_none() {
            start = end.clone();
        }
        if end.is_none() {
            end = start.clone();
        }
        if by_id {
            period.call1((q,))?;
        } else if !start.eq(&end)? {
            return Err(PyValueError::new_err(
                "Для заявок по номеру выберите одни сутки",
            ));
        }
        body.set_item("validFor",obj!(py,"startDateTime"=>format!("{start}T00:00:00"),"endDateTime"=>format!("{end}T23:59:59")))?;
    }
    let suffix = if by_id { "ByUUID" } else { "" };
    Ok((
        format!("Product/CheckRequestStatus{suffix}"),
        params,
        Some(body.into_any()),
    ))
}

#[pyfunction]
pub fn mts_method<'py>(
    action: &str,
    q: &Value<'py>,
    period: &Value<'py>,
) -> PyResult<Request<'py>> {
    let py = q.py();
    let number = q.getattr("number")?;
    let n = trim(number.extract()?);
    let params = PyDict::new(py);
    if matches!(
        action,
        "operation" | "requests" | "request" | "personal-status" | "status"
    ) {
        return status(action, n, q, period);
    }
    if matches!(
        action,
        "comments" | "comments-account" | "charges" | "unpaid"
    ) {
        let items = mts_numbers(
            n,
            matches!(action, "comments-account" | "unpaid"),
            if action.starts_with("comments") {
                300
            } else {
                1000
            },
        )?;
        let (route, body) = match action {
            "charges" => {
                if items.len() > 1 {
                    params.set_item("isBulk", "true")?;
                }
                let rows = PyList::empty(py);
                for i in items {
                    rows.append(obj!(py,"id"=>i))?;
                }
                ("Bills/CheckCharges", rows.into_any())
            }
            "unpaid" => (
                "Bills/GetUnpaidAmountByAccountNumber",
                PyList::new(py, items)?.into_any(),
            ),
            "comments" => (
                "Service/GetCommentsByMSISDN",
                obj!(py,"msisdns"=>items).into_any(),
            ),
            _ => (
                "Service/GetCommentsByAccount",
                obj!(py,"accounts"=>items).into_any(),
            ),
        };
        return Ok((route.into(), params, Some(body)));
    }
    if action == "structure" || action.starts_with("structure-") {
        if let Some(field) = action.strip_prefix("structure-") {
            if !structure(field, n) {
                return Err(PyValueError::new_err(
                    "Проверьте номер для поиска по структуре",
                ));
            }
            params.set_item(field, n)?;
            if matches!(field, "inn" | "account" | "contract") {
                params.set_item("pageNum", q.getattr("page")?)?;
                params.set_item("pageSize", q.getattr("page_size")?)?;
            }
        }
        return Ok(("Service/HierarchyStructure".into(), params, None));
    }
    let account = action.ends_with("-account") || matches!(action, "delivery" | "promise");
    mts_numbers(n, account, 1)?;
    let suffix = if account { "ByAccount" } else { "ByMSISDN" };
    match action.strip_suffix("-account").unwrap_or(action) {
        "payments" | "statement" | "extended" => {
            period.call1((q,))?;
            let start = format!("{}T00:00:00Z", q.getattr("start")?);
            let end = format!("{}T23:59:59Z", q.getattr("end")?);
            let name = if action.starts_with("payments") {
                params.set_item(if account { "accountNumber" } else { "msisdn" }, n)?;
                params.set_item("dateFrom", start)?;
                params.set_item("dateTo", end)?;
                "PaymentHistory"
            } else {
                params.set_item(if account { "account" } else { "msisdn" }, n)?;
                params.set_item("startDateTime", start)?;
                params.set_item("endDateTime", end)?;
                if action.starts_with("extended") {
                    "BillingStatementExtd"
                } else {
                    "BillingStatement"
                }
            };
            return Ok((format!("Bills/{name}{suffix}"), params, None));
        }
        "rules" | "available-rules" => {
            let route = if action.starts_with("available") {
                "Available"
            } else {
                "Provided"
            };
            let body = PyDict::new(py);
            body.set_item(
                if account {
                    "personalAccountNumber"
                } else {
                    "msisdn"
                },
                n,
            )?;
            if action != "available-rules-account" {
                body.set_item("language", "Ru")?;
            }
            return Ok((
                format!("CorporateBudget/{route}Rules{suffix}"),
                params,
                Some(body.into_any()),
            ));
        }
        _ => {}
    }
    let (route, params) = match action {
        "balance-account" => (
            "Bills/CheckBalanceByAccount",
            obj!(py,"accountNo"=>n,"fields"=>"MOAF"),
        ),
        "delivery-phone" => (
            "Bills/DocumentDeliveryMethodByMSISDN",
            obj!(py,"customer.relatedParty.characteristic.name"=>"MSISDN",
            "customer.relatedParty.characteristic.value"=>n,"productRelationship.productLine.name"=>"BillDeliveries"),
        ),
        "personal" => (
            "PersonalData/PersonalDataInfo",
            obj!(py,"contactMedium.phoneNumber"=>n),
        ),
        "sim-list" => {
            return Ok((
                "Resources/GetAvailableSIM".into(),
                params,
                Some(obj!(py,"Msisdn"=>n,"SelectTopN"=>q.getattr("page_size")?).into_any()),
            ));
        }
        "forwarding" => (
            "Product/CallForwardingInfo",
            obj!(py,"productCharacteristic.name"=>"MSISDN","productCharacteristic.value"=>n,"productLine.name"=>"CallForwarding"),
        ),
        "tariffs" => (
            "Product/ProductInfo",
            obj!(py,"marketSegment.characteristic.name"=>"MSISDN","marketSegment.characteristic.value"=>n,
            "category.name"=>"AvailibleTariffPlann","fields"=>"productOffering.externalId,productOffering.productOfferingPrice.price"),
        ),
        "location" => ("Service/CurrentSubscriberLocation", obj!(py,"msisdn"=>n)),
        "rental" => ("Bills/TariffRental", obj!(py,"msisdn"=>n)),
        "sim-type" => ("Resources/SIMType", obj!(py,"msisdn"=>n)),
        "services" | "blocks" | "prices" | "available-services" | "available-blocks" => {
            let data = obj!(py,"category.name"=>"MobileConnectivity","marketSegment.characteristic.name"=>"MSISDN",
                "marketSegment.characteristic.value"=>n,"applyTimeZone"=>"true",
                "productOffering.actionAllowed"=>if action.starts_with("available"){"create"}else{"none"},
                "productOffering.productSpecification.productSpecificationType.name"=>if action.ends_with("blocks"){"block"}else{"service"});
            if action == "prices" {
                data.set_item("fields", "CalculatePrices")?;
            }
            ("Product/ProductInfo", data)
        }
        "promise" => ("Payment/PromisedPaymentParams", obj!(py,"account"=>n)),
        "delivery" => (
            "Bills/DocumentDeliveryMethodByAccount",
            obj!(py,"accountNo"=>n,"productRelationship.productLine.name"=>"BillDeliveries",
            "customer.relatedParty.characteristic.name"=>"Activate","customer.relatedParty.characteristic.value"=>"true"),
        ),
        "balance" => (
            "Bills/CheckBalanceByMSISDN",
            obj!(py,"fields"=>"MOAF","characteristic.name"=>"MSISDN","characteristic.value"=>n),
        ),
        "packages" => (
            "Bills/ValidityInfo",
            obj!(py,"fields"=>"MOAF,forisCounters,h2oProfile,ReturnServices",
            "customerAccount.accountNo"=>n,"customerAccount.productRelationship.product.productLine.name"=>"Counters"),
        ),
        "plan" => (
            "Product/BillPlanInfo",
            obj!(py,"productCharacteristic.name"=>"MSISDN","productCharacteristic.value"=>n,
            "productLine.name"=>"MobileConnectivity","fields"=>concat!("productCharacteristic,place.role,place.externalID,",
                "productOffering.name,productOffering.href,productOffering.externalID,productOffering.validFor,",
                "TariffProductWithRegionalTariff,RegionalTariffInfo")),
        ),
        _ => return Err(PyValueError::new_err("Нет такого метода")),
    };
    Ok((route.into(), params, None))
}
