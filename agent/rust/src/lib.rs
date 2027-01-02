//! Ядро протокола Studio Agent. CPython обслуживает SDK и системные интерфейсы.
use pyo3::prelude::*;
#[macro_use]
mod values;
mod access;
mod channel;
mod controller;
mod diagnostics;
mod enrollment;
mod histories;
mod machine;
mod mcp;
mod projects;
mod providers;
mod replay;
mod requests;
mod settings;
mod socket;
mod software;
mod turns;
mod upgrades;

#[pymodule]
fn studio_core(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<access::Sessions>()?;
    module.add_class::<access::Policy>()?;
    module.add_class::<channel::Connection>()?;
    module.add_class::<channel::Outbox>()?;
    module.add_class::<replay::Replay>()?;
    module.add_class::<socket::Socket>()?;
    module.add_function(wrap_pyfunction!(access::derive_pin, module)?)?;
    histories::register(module)?;
    mcp::register(module)?;
    projects::register(module)?;
    providers::register(module)?;
    requests::register(module)?;
    machine::register(module)?;
    diagnostics::register(module)?;
    enrollment::register(module)?;
    upgrades::register(module)?;
    controller::register(module)?;
    settings::register(module)?;
    software::register(module)?;
    turns::register(module)?;
    module.add("VERSION", env!("CARGO_PKG_VERSION"))
}
