//! Ядро протокола Studio Agent. CPython обслуживает SDK и системные интерфейсы.
use pyo3::prelude::*;
mod access;
mod channel;
mod replay;
mod socket;

#[pymodule]
fn studio_core(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<access::Sessions>()?;
    module.add_class::<access::Policy>()?;
    module.add_class::<channel::Connection>()?;
    module.add_class::<channel::Outbox>()?;
    module.add_class::<replay::Replay>()?;
    module.add_class::<socket::Socket>()?;
    module.add_function(wrap_pyfunction!(access::derive_pin, module)?)?;
    module.add("VERSION", env!("CARGO_PKG_VERSION"))
}
