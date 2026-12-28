"""Квитанции, адресат хода и отложенные ответы моста."""
from dataclasses import dataclass
from functools import partial

from .reference_agent_exchange import agent_reply_data
from .reference_agent_turns import reserve_turn, restore_turn
from .reference_bridge_events import bridge_live_event, bridge_phone_turn
from .reference_bridge_inbox import dispatch_frame
from .reference_bridge_requests import receipt_finished, receipt_rollback, receipt_rollback_done
from .reference_relay import cli_request


class BridgeInitiator:
    __slots__ = ("user_id",)

    def __init__(self, user_id):
        self.user_id = user_id


class BridgeMemberTurn:
    __slots__ = ()

    def accepted(self, turn):
        pass


class BridgeMirrorTurn:
    def __init__(self, request, project):
        self.request, self.project = request, project
        self.turn = None

    def accepted(self, turn):
        if isinstance(turn, str):
            self.turn = turn


class BridgeReceipt:
    def __init__(self, op, task, at):
        self.op, self.task, self.at = op, task, at


@dataclass
class CliIncoming:
    turn: str
    queue: object
    task: object
    purpose: str | None = None
    size: int = 0
    parts: int = 0
    complete: bool = False


def bridge_turn_reservation(records, key, mine, maximum):
    previous = reserve_turn(records, key, mine, maximum)
    return partial(restore_turn, records, key, mine, previous)


def bridge_receipt_start(records, key, op, call, tasks, now):
    if key is None:
        return call
    task = tasks.ensure_future(call)
    held = records[key] = BridgeReceipt(op, task, now())
    task.add_done_callback(partial(receipt_finished, records, key, held))
    return tasks.shield(task)


def bridge_receipt_abort(records, key, error, undo):
    task = receipt_rollback(records, key, error, undo)
    if task is not None:
        task.add_done_callback(partial(receipt_rollback_done, undo))


def bridge_open_call(links, aid, token, current_loop, offline):
    link = links.get(aid)
    if link is None:
        raise offline()
    rid = token(8)
    future = current_loop().create_future()
    link.pending[rid] = future
    return link, rid, future


def bridge_result(frame, refusal):
    data = agent_reply_data(frame)
    if data is None:
        raise refusal(frame)
    return data


def bridge_check_finished(link, task):
    link.studio_checks -= 1


def bridge_dispatch(link, frame, links, watchers, kinds, handlers, callbacks):
    protocol, background, check, recover = handlers
    try:
        kind = dispatch_frame(link, frame, links)
    except ValueError as exc:
        raise protocol(str(exc)) from None
    if kind == "studio_check":
        task = background(check(link, frame["id"], frame.get("probe") is True))
        task.add_done_callback(partial(bridge_check_finished, link))
    elif kind == "studio_api":
        try:
            link.studio_api.receive(frame)
        except ValueError:
            raise protocol("studio_api") from None
    elif kind == "ev":
        return bridge_live_event(link, frame, kinds, watchers, callbacks)
    elif kind == "completions":
        recover(link, frame)
    return True


def bridge_phone_delivery(db, link, item, done, callbacks):
    found = bridge_phone_turn(db, link.agent_id, item)
    if found is None:
        return False
    turn, scope, active = found
    if done:
        background, ack, finish = callbacks
        background(ack(link, turn))
        if not active:
            finish(link.agent_id, turn, completed=scope)
    return active


def cli_busy_reply(relay, rejected):
    rid, action = rejected
    if action != "busy":
        raise ValueError
    reply = relay.background(relay._busy(rid))
    relay.replies.add(reply)
    reply.add_done_callback(relay.replies.discard)


def cli_prepare_request(body, path, beta, purpose, initial, current):
    config, token = current
    headers = cli_request(body, path, beta, purpose, initial, config)
    url = config.api_url + path
    timeout = config.timeout_ms / 1000
    return url, headers, token, timeout
