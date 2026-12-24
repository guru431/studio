"""Studio CLI. Администратор задаёт профиль, право на запросы модели живёт только на время хода."""
import json
import re
import secrets

import httpx
from cryptography.fernet import InvalidToken
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

import cleaner_route
import clock
import db
import forms
import sections
import security
import state
import upstream

MODELS = {"model": "ANTHROPIC_MODEL", "small": "ANTHROPIC_SMALL_FAST_MODEL", "ccr": "CCR_CLAUDE_CODE_MODEL",
          "codexl": "CODEXL_CLAUDE_CODE_MODEL", **{k: f"ANTHROPIC_DEFAULT_{k.upper()}_MODEL"
                                                 for k in ("fable", "opus", "sonnet", "haiku")}}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]/@+-]{0,299}")
FORBIDDEN = {"code": "studio_cli", "message": "Нет доступа к Studio CLI"}


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    enabled: bool = False
    api_url: str = Field("", max_length=2048)
    api_key: str = Field("", max_length=512, pattern=r"^[!-~]*$", exclude=True, repr=False)
    model: str = "qwen-flash-next"
    aliases: dict[str, str] = Field(default_factory=dict)
    context: int = Field(1048576, gt=0, le=999999999)
    output: int = Field(32768, gt=0, le=999999999)
    compact: int = Field(934000, gt=0, le=999999999)
    effort: str = "high"
    timeout_ms: int = Field(3000000, gt=0, le=999999999)
    disable_traffic: bool = True
    disable_telemetry: bool = True
    disable_cost_warnings: bool = True

    def profile(self):
        env = {key: self.aliases.get(k) or self.model for k, key in MODELS.items()}
        env.update(CLAUDE_CODE_MAX_CONTEXT_TOKENS=str(self.context), CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(self.output),
                   CLAUDE_CODE_AUTO_COMPACT_WINDOW=str(self.compact), CLAUDE_CODE_EFFORT_LEVEL=self.effort,
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=str(int(self.disable_traffic)),
                   DISABLE_TELEMETRY=str(self.disable_telemetry).lower(),
                   DISABLE_COST_WARNINGS=str(self.disable_cost_warnings).lower(), API_TIMEOUT_MS=str(self.timeout_ms))
        return {"env": env}


class AdminConfig(Config):
    # null — выключено, "main" — основная модель, иначе отдельная модель того же шлюза.
    vision_model: str | None = None


def vision():
    row = state.DB.execute("SELECT vision_model FROM studio_android WHERE id=1").fetchone()
    return row[0] if row else None


def settings():
    row = state.DB.execute("SELECT enabled, settings, token_enc FROM studio_cli").fetchone()
    if row is None:
        return {**AdminConfig().model_dump(), "token_set": False}
    diagnostics = {"token_set": bool(row["token_enc"]), "vision_model": vision()}
    if diagnostics["token_set"]:
        try:
            security.decrypt(row["token_enc"])
        except InvalidToken:
            diagnostics.update(token_set=False, reenter=True)
    return {**json.loads(row["settings"]), "enabled": bool(row["enabled"]), **diagnostics}


def _bad(message):
    raise HTTPException(422, {"code": "studio_cli", "message": message})


def gateway(url):
    return upstream.is_allowed(url) and not (cleaner_route.forced() and cleaner_route.is_external_url(url))


async def save(request: Request):
    try:
        config = AdminConfig.model_validate_json(await forms.read_body(request, 16384))
        url = config.api_url = config.api_url.rstrip("/")
        target = httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        _bad("Проверьте параметры Studio CLI")
    if url and (target.scheme not in ("http", "https") or not target.host or target.userinfo or "@" in url
                or target.path != "/" or "?" in url or "#" in url or not re.fullmatch(r"[!-~]+", url)):
        _bad("Укажите адрес шлюза без пути, логина и параметров")
    if config.enabled and not gateway(url):
        _bad("Проверьте адрес шлюза, список разрешённых адресов и правила Cleaner")
    if (config.effort not in EFFORTS or not MODEL.fullmatch(config.model)
            or config.vision_model is not None and not MODEL.fullmatch(config.vision_model)
            or set(config.aliases) - (MODELS.keys() - {"model"})
            or any(v and not MODEL.fullmatch(v) for v in config.aliases.values())):
        _bad("Проверьте модель и усилие Studio CLI")
    if config.compact >= config.context or config.output > config.context:
        _bad("Порог сжатия должен быть меньше контекста, а ответ должен помещаться в контекст")
    previous = state.DB.execute("SELECT settings, token_enc FROM studio_cli").fetchone()
    same = previous and json.loads(previous[0])["api_url"] == url
    encrypted = security.encrypt(config.api_key) if config.api_key else previous[1] if same else None
    if config.enabled and not encrypted:
        _bad("Введите ключ при первом включении или смене адреса шлюза")
    with sections.transaction():
        # Прежняя версия Studio при откате читает group_id. Новый код определяет группу по system_key.
        state.DB.execute("INSERT OR REPLACE INTO studio_cli(id, enabled, group_id, settings, token_enc)"
                         " VALUES(1, ?, (SELECT id FROM access_groups WHERE system_key=?), ?, ?)",
                         (config.enabled, db.STUDIO_CLI_GROUP_KEY,
                          config.model_dump_json(exclude={"enabled", "vision_model"}), encrypted))
        state.DB.execute("INSERT OR REPLACE INTO studio_android(id,vision_model) VALUES(1, ?)", (config.vision_model,))
        state.DB.execute("DELETE FROM studio_android_checks")
        if not config.enabled or not same:
            state.DB.execute("DELETE FROM studio_cli_turns")
    return settings()


def allowed(uid):
    return state.DB.execute(
        "SELECT 1 FROM users u JOIN studio_cli c ON c.enabled=1 WHERE u.id=? AND NOT u.disabled"
        " AND (u.is_admin OR EXISTS (SELECT 1 FROM access_groups g JOIN access_group_members m ON m.group_id=g.id"
        " WHERE g.system_key=? AND m.user_id=u.id))", (uid, db.STUDIO_CLI_GROUP_KEY)).fetchone() is not None


def available(uid, owner_id):
    return allowed(uid) and (uid == owner_id or allowed(owner_id))


def require(uid, owner_id=None):
    if not available(uid, uid if owner_id is None else owner_id):
        raise HTTPException(403, FORBIDDEN)


def catalog():
    data = settings()
    model = data["model"]
    return {"models": [{"id": model, "label": model}], "efforts": list(EFFORTS),
            "defaults": {"model": model, "effort": data["effort"]}, "context": data["context"]}


def info(uid):
    return {"allowed": True} if allowed(uid) else None


def configure(uid, aid, op, args, *, android=False):
    require(uid)
    data = settings()
    vision_model = data.pop("vision_model")
    data.pop("token_set")
    if data.pop("reenter", False):
        raise HTTPException(409, {"code": "studio_cli", "message": "Введите ключ Studio CLI заново"})
    config = Config(**data)
    if not gateway(config.api_url):
        raise HTTPException(409, {"code": "studio_cli", "message": "Шлюз Studio CLI недоступен по правилам сервера"})
    if args.get("model") not in (None, config.model) or args.get("effort") not in (None, *EFFORTS):
        _bad("Модель Studio CLI задаёт администратор")
    args["model"] = config.model
    if android:
        args["android_profile"] = {k: data[k] for k in ("model", "context", "output", "compact", "timeout_ms")}
        args["android_profile"].update(effort=args.get("effort") or config.effort,
                                       vision_model=config.model if vision_model == "main" else vision_model)
    else:
        args["studio_settings"] = config.profile()
    if op == "turn":
        turn = args["studio_turn"] = secrets.token_hex(16)
        now = clock.NOW()
        state.DB.execute("DELETE FROM studio_cli_turns WHERE created<?", (now - 86400,))
        state.DB.execute("INSERT INTO studio_cli_turns(agent_id,turn,user_id,project,chat,created) VALUES(?,?,?,?,?,?)",
                         (aid, turn, uid, args["project"], args["chat"], now))


def finish(aid, turn, *, completed: tuple[str, str] | None = None):
    if isinstance(turn, str) and len(turn) == 32:
        if completed:
            now = clock.NOW()
            state.DB.execute("INSERT INTO code_chats(user_id,agent_id,project,session_id,state,created,updated,engine)"
                             " SELECT a.user_id,t.agent_id,t.project,t.chat,'open',?,?,'studio' FROM studio_cli_turns t"
                             " JOIN agents a ON a.id=t.agent_id WHERE t.agent_id=? AND t.turn=? AND t.project=? AND t.chat=?"
                             " ON CONFLICT(agent_id,session_id) DO NOTHING", (now, now, aid, turn, *completed))
            state.DB.execute("DELETE FROM studio_cli_turns WHERE agent_id=? AND turn=? AND project=? AND chat=?",
                             (aid, turn, *completed))
            return
        state.DB.execute("DELETE FROM studio_cli_turns WHERE agent_id=? AND turn=?", (aid, turn))
