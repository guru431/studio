//! Операции над подключениями, их транспортом и файлами в текущей задаче asyncio.
use crate::async_task::{Io, Task, Value};
use crate::integration_flows::close;
use pyo3::prelude::*;

mod bases;
mod catalogues;
mod cleaner;
mod disk;
mod file_rpc;
mod knowledge;
mod owui;
mod rpc;
mod sections;
mod sockets;
mod sources;
pub(super) use file_rpc::file_rpc_handle;

type Reply = PyResult<Value>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    bases::register(m)?;
    catalogues::register(m)?;
    cleaner::register(m)?;
    disk::register(m)?;
    file_rpc::register(m)?;
    knowledge::register(m)?;
    owui::register(m)?;
    rpc::register(m)?;
    sections::register(m)?;
    sockets::register(m)?;
    sources::register(m)
}
