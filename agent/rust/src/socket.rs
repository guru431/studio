//! WebSocket v1 поверх потока TCP/TLS системного адаптера. Рукопожатие, ключ,
//! маскирование, фрагментация и управляющие кадры принадлежат одному соединению.
use pyo3::{exceptions::PyConnectionError, prelude::*, types::PyBytes};
use std::collections::VecDeque;
use std::io::{self, Read, Write};
use tungstenite::{
    Error, HandshakeError, Message, WebSocket,
    client::{IntoClientRequest, client_with_config},
    handshake::{MidHandshake, client::ClientHandshake},
    protocol::{CloseFrame, WebSocketConfig},
};

#[derive(Default)]
struct Pipe {
    input: VecDeque<u8>,
    output: Vec<u8>,
}

impl Read for Pipe {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.input.is_empty() {
            Err(io::ErrorKind::WouldBlock.into())
        } else {
            self.input.read(buf)
        }
    }
}

impl Write for Pipe {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        self.output.extend_from_slice(buf);
        Ok(buf.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

enum State {
    Opening(MidHandshake<ClientHandshake<Pipe>>),
    Connected(WebSocket<Pipe>),
    Failed,
}

// Ошибка библиотеки может содержать URL, заголовок или ответ. За границу ядра выходит только тип.
fn failed() -> PyErr {
    PyConnectionError::new_err("Канал Studio недоступен")
}

#[pyclass]
pub struct Socket {
    state: State,
}

impl Socket {
    fn pipe(&mut self) -> PyResult<&mut Pipe> {
        match &mut self.state {
            State::Opening(pending) => Ok(pending.get_mut().get_mut()),
            State::Connected(ws) => Ok(ws.get_mut()),
            State::Failed => Err(failed()),
        }
    }

    fn ws(&mut self) -> PyResult<&mut WebSocket<Pipe>> {
        match &mut self.state {
            State::Connected(ws) => Ok(ws),
            _ => Err(failed()),
        }
    }
}

#[pymethods]
impl Socket {
    #[new]
    fn new(uri: &str, authorization: &str, user_agent: &str, limit: usize) -> PyResult<Self> {
        let mut req = uri.into_client_request().map_err(|_| failed())?;
        let headers = req.headers_mut();
        headers.insert(
            "Authorization",
            authorization.parse().map_err(|_| failed())?,
        );
        headers.insert("User-Agent", user_agent.parse().map_err(|_| failed())?);
        let config = WebSocketConfig::default()
            .max_message_size(Some(limit))
            .max_frame_size(Some(limit));
        match client_with_config(req, Pipe::default(), Some(config)) {
            Err(HandshakeError::Interrupted(handshake)) => Ok(Self {
                state: State::Opening(handshake),
            }),
            _ => Err(failed()),
        }
    }

    fn feed(&mut self, raw: &[u8]) -> PyResult<bool> {
        self.pipe()?.input.extend(raw);
        if matches!(self.state, State::Opening(_)) {
            let State::Opening(pending) = std::mem::replace(&mut self.state, State::Failed) else {
                return Err(failed());
            };
            self.state = match pending.handshake() {
                Ok((ws, _)) => State::Connected(ws),
                Err(HandshakeError::Interrupted(next)) => State::Opening(next),
                Err(HandshakeError::Failure(_)) => return Err(failed()),
            };
        }
        Ok(matches!(self.state, State::Connected(_)))
    }

    fn output<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        Ok(PyBytes::new(py, &std::mem::take(&mut self.pipe()?.output)))
    }

    fn send(&mut self, py: Python<'_>, text: String) -> PyResult<()> {
        let ws = self.ws()?;
        py.detach(|| ws.send(Message::Text(text.into())))
            .map_err(|_| failed())
    }

    fn ping(&mut self, token: u64) -> PyResult<()> {
        self.ws()?
            .send(Message::Ping(token.to_be_bytes().to_vec().into()))
            .map_err(|_| failed())
    }

    fn close(&mut self, code: u16) -> PyResult<()> {
        self.ws()?
            .close(Some(CloseFrame {
                code: code.into(),
                reason: Default::default(),
            }))
            .map_err(|_| failed())
    }

    /// Пропускаем двоичные сообщения. Автоматический ответ на ping/close нужно отправить до чтения TCP.
    fn next(&mut self, py: Python<'_>) -> PyResult<(Option<String>, Option<u16>, Option<u64>)> {
        let ws = self.ws()?;
        loop {
            match py.detach(|| ws.read()) {
                Ok(Message::Text(text)) => return Ok((Some(text.to_string()), None, None)),
                Ok(Message::Close(frame)) => {
                    let _ = ws.flush();
                    return Ok((None, Some(frame.map_or(1005, |f| f.code.into())), None));
                }
                Ok(Message::Pong(payload)) if payload.len() == 8 => {
                    let token =
                        u64::from_be_bytes(payload.as_ref().try_into().map_err(|_| failed())?);
                    return Ok((None, None, Some(token)));
                }
                Ok(_) => continue,
                Err(Error::Io(e)) if e.kind() == io::ErrorKind::WouldBlock => {
                    return Ok((None, None, None));
                }
                Err(_) => return Err(failed()),
            }
        }
    }
}
