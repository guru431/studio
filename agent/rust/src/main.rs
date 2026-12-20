//! Windows. Сохраняем контракт запуска при обновлении из прежней версии.
#![cfg_attr(windows, windows_subsystem = "windows")]

use std::env;
use std::io;
use std::process::{self, Command, ExitCode};

fn launch() -> io::Result<u8> {
    let mut args = env::args_os().skip(1);
    let probe = match args.next() {
        Some(flag) if flag == "--probe" && args.next().is_none() => true,
        Some(_) => return Ok(64),
        None => false,
    };
    let exe = env::current_exe()?;
    let repo = exe.parent().ok_or(io::ErrorKind::NotFound)?;
    let python = repo.join(".venv/Scripts/pythonw.exe");
    let script = repo.join("studio_agent.pyw");
    if !python.is_file() || !script.is_file() {
        return Ok(78);
    }
    if probe {
        return Ok(0);
    }
    // Если файл исчезнет, работающий адаптер сам восстановит ярлык и команду входа.
    let result = Command::new(python)
        .args(["-E", "-s", "-B"])
        .arg(script)
        .current_dir(repo)
        .env("STUDIO_AGENT_LAUNCHER", process::id().to_string())
        .status()?;
    Ok(result
        .code()
        .and_then(|code| u8::try_from(code).ok())
        .unwrap_or(1))
}

fn main() -> ExitCode {
    ExitCode::from(launch().unwrap_or(78))
}
