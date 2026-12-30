//! Короткие подписи сессий. Заголовок не хранится и не участвует в авторизации.
use crate::text::trim;
use pyo3::prelude::*;
use regex::Regex;
use std::sync::LazyLock;

fn version(s: &str) -> String {
    s.replace('_', ".")
        .trim_end_matches(".0")
        .chars()
        .take(32)
        .collect()
}

fn platform(name: &str, ua: &str, pattern: &Regex) -> String {
    let Some(c) = pattern.captures(ua) else {
        return name.to_owned();
    };
    let v = version(&c[1]);
    // Замороженные версии браузеров не указывают на реальную версию ОС.
    if v.is_empty()
        || matches!(
            (name, v.as_str()),
            ("macOS", "10.15" | "10.15.7") | ("iOS" | "iPadOS", "18.6")
        )
    {
        name.to_owned()
    } else {
        format!("{name} {v}")
    }
}

fn android_model(ua: &str) -> Option<String> {
    static MODEL: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"Android[^;)]*;([^)]*)\)").unwrap());
    static LOCALE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[a-z]{2}(?:[-_][A-Z]{2})?$").unwrap());
    static HIDDEN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{C}\p{Z}&&[^ ]]").unwrap());
    let c = MODEL.captures(ua)?;
    let model = c[1]
        .rsplit(';')
        .map(|s| trim(s).split(" Build/").next().unwrap_or_default())
        .find(|s| !matches!(*s, "" | "K" | "wv" | "U" | "Mobile") && !LOCALE.is_match(s))?;
    let s: String = HIDDEN.replace_all(model, "").chars().take(100).collect();
    (!s.is_empty()).then_some(s)
}

/// Браузер, ОС, доступная модель. Неизвестное — None, исходная строка не возвращается.
#[pyfunction]
pub fn session_device(
    user_agent: Option<&str>,
) -> (Option<String>, Option<String>, Option<String>) {
    static BROWSERS: LazyLock<Vec<(&str, Regex)>> = LazyLock::new(|| {
        [
            ("Edge", r"(?:Edg|EdgA|EdgiOS)/([\d.]+)"),
            ("Opera", r"(?:OPR|OPiOS)/([\d.]+)"),
            ("Яндекс Браузер", r"YaBrowser/([\d.]+)"),
            ("Samsung Internet", r"SamsungBrowser/([\d.]+)"),
            ("Firefox", r"(?:Firefox|FxiOS)/([\d.]+)"),
            ("Chrome", r"(?:Chrome|CriOS)/([\d.]+)"),
            ("Safari", r"Version/([\d.]+).*Safari/"),
        ]
        .into_iter()
        .map(|(name, pattern)| (name, Regex::new(pattern).unwrap()))
        .collect()
    });
    static IOS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?:CPU(?: iPhone)? OS|iPhone OS) ([\d_]+)").unwrap());
    static MAC: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"Mac OS X ([\d_]+)").unwrap());
    static ANDROID: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"Android[ /]([\d.]+)").unwrap());
    static WIN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"Windows NT ([\d.]+)").unwrap());
    let s = user_agent.unwrap_or_default();
    let ua = s.char_indices().nth(2048).map_or(s, |(i, _)| &s[..i]);
    let browser = BROWSERS.iter().find_map(|(name, re)| {
        re.captures(ua)
            .map(|c| format!("{name} {}", version(&c[1])))
    });
    let mut model = None;
    let os = if ua.contains("iPhone")
        || ua.contains("iPad")
        || ua.contains("iPod")
        || ua.contains("Macintosh") && ua.contains("Mobile/")
    {
        let ipad = ua.contains("iPad") || ua.contains("Macintosh");
        model = Some(
            if ipad {
                "iPad"
            } else if ua.contains("iPod") {
                "iPod"
            } else {
                "iPhone"
            }
            .to_owned(),
        );
        platform(if ipad { "iPadOS" } else { "iOS" }, ua, &IOS)
    } else if ua.contains("Android") {
        model = android_model(ua);
        if ua.contains("Android 10; K)") {
            "Android".to_owned()
        } else {
            platform("Android", ua, &ANDROID)
        }
    } else if ua.contains("Windows") {
        WIN.captures(ua)
            .map_or("Windows", |c| match &c[1] {
                "10.0" => "Windows 10/11",
                "6.3" => "Windows 8.1",
                "6.2" => "Windows 8",
                "6.1" => "Windows 7",
                _ => "Windows",
            })
            .to_owned()
    } else if ua.contains("CrOS") {
        "ChromeOS".to_owned()
    } else if ua.contains("Macintosh") || ua.contains("Mac OS X") {
        platform("macOS", ua, &MAC)
    } else if ua.contains("Linux") {
        "Linux".to_owned()
    } else {
        return (browser, None, None);
    };
    (browser, Some(os), model)
}
