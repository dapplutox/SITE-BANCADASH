#!/usr/bin/env python3
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import shutil
import subprocess
import threading
import tempfile
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

import institucional


ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get(
    "BANCADASH_DB", os.path.join(ROOT, "data", "bancadash.sqlite3")
)
COOKIE_NAME = "bancadash_session"
SESSION_SECONDS = 7 * 24 * 60 * 60
PASSWORD_ROUNDS = 310000
MAX_JSON_BYTES = 1024 * 1024
MAX_PRINT_BYTES = 5 * 1024 * 1024
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,31}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
ALLOWED_CURRENCIES = {"BRL", "EUR", "USD", "USDT"}
ALLOWED_KINDS = {"entry", "cost", "deposit", "withdrawal"}
LOG = logging.getLogger("bancadash")
STATIC_FILES = {
    "/arbix.css": ("arbix.css", "text/css; charset=utf-8"),
    "/arbix.js": ("arbix.js", "text/javascript; charset=utf-8"),
}
# Domínio público (ex.: banca.seudominio.com). Vazio = uso somente local.
DOMAIN = (
    os.environ.get("BANCADASH_DOMAIN") or os.environ.get("RAILWAY_PUBLIC_DOMAIN") or ""
).strip().lower()
HOSTED = bool(DOMAIN or os.environ.get("RAILWAY_ENVIRONMENT"))
# No domínio, o cadastro fica fechado, exceto com BANCADASH_SIGNUP=1.
SIGNUP_OPEN = not HOSTED or os.environ.get("BANCADASH_SIGNUP") == "1"
LOGIN_WINDOW = 15 * 60
LOGIN_MAX_FAILURES = 10
LOGIN_FAILURES = {}
LOGIN_LOCK = threading.Lock()


def login_attempts(client, add=False):
    now = time.monotonic()
    with LOGIN_LOCK:
        recent = [t for t in LOGIN_FAILURES.get(client, []) if now - t < LOGIN_WINDOW]
        if add:
            recent.append(now)
        LOGIN_FAILURES[client] = recent
        return len(recent)


class AppError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Database:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        self.initialize()
        if os.name == "posix":
            os.chmod(path, 0o600)

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        with self.connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    username_key TEXT NOT NULL UNIQUE,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
                CREATE TABLE IF NOT EXISTS settings (
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    key TEXT NOT NULL,
                    cents INTEGER NOT NULL,
                    PRIMARY KEY (user_id, key)
                );
                CREATE TABLE IF NOT EXISTS movements (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    day TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    description TEXT NOT NULL,
                    amount INTEGER NOT NULL,
                    profit INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'settled',
                    projected INTEGER,
                    currency TEXT NOT NULL DEFAULT 'BRL',
                    amount_currency TEXT NOT NULL DEFAULT 'BRL',
                    legs TEXT,
                    surebet TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS movements_user_day
                    ON movements(user_id, day DESC, created_at DESC);
                CREATE TABLE IF NOT EXISTS houses (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    account TEXT NOT NULL,
                    address TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, name, account)
                );
                CREATE TABLE IF NOT EXISTS entry_prints (
                    id TEXT PRIMARY KEY,
                    movement_id TEXT NOT NULL REFERENCES movements(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    data BLOB NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS prints_movement
                    ON entry_prints(user_id, movement_id, created_at);
                """
            )
            movement_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(movements)")
            }
            if "settled_day" not in movement_columns:
                connection.execute("ALTER TABLE movements ADD COLUMN settled_day TEXT")
            connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),))


def now_text():
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def bounded_text(value, label, maximum, required=False):
    if not isinstance(value, str):
        raise AppError(400, "Informe " + label + ".")
    value = value.strip()
    if required and not value:
        raise AppError(400, "Informe " + label + ".")
    if len(value) > maximum:
        raise AppError(400, label.capitalize() + " excede o limite permitido.")
    return value


def checked_https_url(value, label, maximum):
    value = bounded_text(value, label, maximum)
    if not value:
        return value
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
    except ValueError:
        hostname = None
        parts = None
    if (
        not parts
        or parts.scheme != "https"
        or not hostname
        or parts.username
        or parts.password
    ):
        raise AppError(400, "Informe um link HTTPS válido para " + label + ".")
    return value


def checked_day(value):
    if not isinstance(value, str) or not DAY_RE.fullmatch(value):
        raise AppError(400, "Informe uma data válida.")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise AppError(400, "Informe uma data válida.")
    return value


def checked_month(value):
    if not isinstance(value, str) or not MONTH_RE.fullmatch(value):
        raise AppError(400, "Informe uma competência válida.")
    try:
        date.fromisoformat(value + "-01")
    except ValueError:
        raise AppError(400, "Informe uma competência válida.")
    return value


def checked_cents(value, label, minimum=None, maximum=100000000000):
    if isinstance(value, bool) or not isinstance(value, int):
        raise AppError(400, "Informe um valor válido para " + label + ".")
    if abs(value) > maximum or (minimum is not None and value < minimum):
        raise AppError(400, "Valor inválido para " + label + ".")
    return value


def checked_projected_profit(value):
    """Lucro projetado usado como lucro realizado; nunca assume zero."""
    if value is None:
        raise AppError(
            400,
            "Esta entrada não tem lucro projetado, por isso não foi concluída. "
            "Não foi possível calculá-lo: são necessárias pelo menos duas apostas "
            "confirmadas, em resultados diferentes, com valor, odd e cotação.",
        )
    return checked_cents(value, "lucro projetado")


def checked_id(value, label="identificador"):
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise AppError(400, "Informe um " + label + " válido.")
    return value


def encode_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def surebet_rate_brl(leg):
    rate = leg.get("rate_brl")
    if rate is None and leg.get("currency") == "BRL":
        return 10000
    return rate


def surebet_stake_total_brl(legs):
    total = 0
    has_confirmed_leg = False
    for leg in legs:
        if leg["status"] != "confirmed":
            continue
        has_confirmed_leg = True
        stake = leg["stake"]
        rate = surebet_rate_brl(leg)
        if stake is None:
            continue
        if stake <= 0:
            raise AppError(400, "Informe um valor positivo para cada stake identificada.")
        if rate is None:
            raise AppError(400, "Informe a cotação para converter a stake para reais.")
        total += int(
            (Decimal(stake) * Decimal(rate) / Decimal(10000)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
    if not has_confirmed_leg:
        return 0
    if total <= 0:
        raise AppError(400, "Registre ao menos uma perna confirmada com valor.")
    return checked_cents(total, "valor total aplicado", 1)


def calculate_surebet(legs, rate_for=surebet_rate_brl):
    """Lucro mínimo garantido, em centavos de real, a partir das apostas por casa.

    Cada seleção é um resultado coberto (apostas na mesma seleção somam). Uma
    perna sem seleção identificada conta como um resultado próprio, como nas
    linhas da calculadora SureBet.
    """
    if len(legs) < 2 or any(leg.get("status") == "planned" for leg in legs):
        return None
    returns = {}
    total_stake = 0
    for index, leg in enumerate(legs):
        selection = " ".join(str(leg.get("selection") or "").split()).casefold()
        if not selection or selection == "seleção não identificada":
            selection = index
        stake = leg.get("stake")
        if stake is None or stake <= 0:
            return None
        try:
            odds = Decimal(str(leg.get("odds") or "").replace(",", "."))
        except InvalidOperation:
            return None
        if not odds.is_finite() or odds < 1:
            return None
        rate = rate_for(leg)
        if rate is None:
            return None
        stake_brl = int(
            (Decimal(stake) * Decimal(rate) / Decimal(10000)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        payout_brl = int(
            (Decimal(stake) * odds * Decimal(rate) / Decimal(10000)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        total_stake += stake_brl
        returns[selection] = returns.get(selection, 0) + payout_brl
    if len(returns) < 2:
        return None
    return {
        "stake_brl": checked_cents(total_stake, "valor total aplicado", 1),
        "projected_brl": checked_cents(
            min(returns.values()) - total_stake, "lucro projetado"
        ),
    }


def calculate_surebet_realized(legs):
    if not legs or any(
        leg["status"] != "confirmed" or leg.get("result", "pending") == "pending"
        for leg in legs
    ):
        return None
    profit_brl = 0
    for leg in legs:
        result = leg.get("result", "pending")
        if result not in ("won", "lost", "void"):
            return None
        stake = leg["stake"]
        rate = surebet_rate_brl(leg)
        if rate is None:
            return None
        if result == "void":
            continue
        if result == "lost":
            if stake is None or stake <= 0:
                return None
            leg_profit = -Decimal(stake)
        elif leg.get("net_profit") is not None:
            leg_profit = Decimal(leg["net_profit"])
        else:
            if stake is None or stake <= 0:
                return None
            try:
                odds = Decimal(leg["odds"].replace(",", "."))
            except (InvalidOperation, AttributeError):
                return None
            if not odds.is_finite() or odds < 1:
                return None
            leg_profit = Decimal(stake) * (odds - Decimal(1))
        profit_brl += int(
            (leg_profit * Decimal(rate) / Decimal(10000)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
    return checked_cents(profit_brl, "lucro realizado")


OCR_AMOUNT_RE = re.compile(r"-?\d[\d.,]*")


def ocr_cents(value):
    cleaned = value.strip().replace(" ", "").replace("\u00a0", "")
    if "," in cleaned and "." in cleaned:
        separator = "," if cleaned.rfind(",") > cleaned.rfind(".") else "."
        thousands = "." if separator == "," else ","
        cleaned = cleaned.replace(thousands, "").replace(separator, ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif cleaned.count(".") > 1:
        whole, fraction = cleaned.rsplit(".", 1)
        cleaned = whole.replace(".", "") + "." + fraction
    try:
        amount = Decimal(cleaned)
    except InvalidOperation:
        raise AppError(422, "Não consegui ler um valor do print.")
    if not amount.is_finite() or abs(amount) > Decimal("1000000000"):
        raise AppError(422, "Um valor do print está fora do limite aceito.")
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def ocr_currency(text):
    upper = text.upper()
    if "USDT" in upper:
        return "USDT"
    if "BRL" in upper or "R$" in upper:
        return "BRL"
    if "EUR" in upper or "€" in upper:
        return "EUR"
    if "USD" in upper or "$" in upper:
        return "USD"
    return None


def ocr_labeled_amount(lines, start, end, label_pattern):
    label_re = re.compile(label_pattern, re.I)
    for index in range(max(0, start), min(len(lines), end)):
        match = label_re.search(lines[index])
        if not match:
            continue
        tail = lines[index][match.end():]
        currency = ocr_currency(lines[index])
        amount = OCR_AMOUNT_RE.search(tail)
        if amount:
            currency = currency or ocr_currency(tail)
            return ocr_cents(amount.group()), currency
        for following in lines[index + 1:min(index + 3, len(lines))]:
            amount = OCR_AMOUNT_RE.search(following)
            if amount:
                currency = currency or ocr_currency(following)
                return ocr_cents(amount.group()), currency
    return None, None


def normalized_event_parts(event):
    value = unicodedata.normalize("NFKD", event).encode("ascii", "ignore").decode("ascii").lower()
    value = re.sub(r"\bdaclau\b|\bvaclau\b", "waclaw", value)
    value = re.sub(r"\bladislau\b", "ladislav", value)
    if re.search(r"\b(?:vs?\.?|us)\b", value):
        parts = re.split(r"\b(?:vs?\.?|us)\b", value, maxsplit=1)
    elif re.search(r"\s[-–—]\s", value):
        parts = re.split(r"\s[-–—]\s", value, maxsplit=1)
    else:
        parts = [value]
    normalized = []
    for part in parts:
        part = re.sub(r"\b(?:table|tennis|football|soccer|basketball|ncaa)\b", " ", part)
        normalized.append(sorted(set(re.findall(r"[a-z]+", part))))
    return [team for team in normalized if team]


def matching_events(first, second):
    first_teams = normalized_event_parts(first)
    second_teams = normalized_event_parts(second)
    if not first_teams or not second_teams:
        return False

    def similarity(first_team, second_team):
        shared = len(set(first_team).intersection(second_team))
        return shared / min(len(first_team), len(second_team)) if first_team and second_team else 0

    if len(first_teams) == 1 or len(second_teams) == 1:
        partial, complete = (
            (first_teams, second_teams)
            if len(first_teams) == 1
            else (second_teams, first_teams)
        )
        return max(similarity(partial[0], team) for team in complete) >= 0.65
    direct = (similarity(first_teams[0], second_teams[0]) + similarity(first_teams[1], second_teams[1])) / 2
    reversed_order = (similarity(first_teams[0], second_teams[1]) + similarity(first_teams[1], second_teams[0])) / 2
    return max(direct, reversed_order) >= 0.62


EVENT_LINE_RE = re.compile(
    r"(.+?)\s+(?:vs?\.?|us)\s+(.+)|(.+?)\s+[-–—]\s+(.+)",
    re.I,
)


def event_anchor_indices(lines):
    indices = []
    for index, line in enumerate(lines):
        match = EVENT_LINE_RE.search(line)
        if not match:
            continue
        normalized_line = re.sub(r"^[•·\-\s,]+", "", line)
        if match.group(3):
            if re.match(r"^(?:table\s+tennis|football)\s*[-:]", normalized_line, re.I):
                continue
            if re.search(
                r"\b(?:moneyline|spread|handicap|ticket number|accepted date|graded date|"
                r"return|to win|odds|amount|status|description|bowl|superdome|stadium|arena)\b",
                normalized_line,
                re.I,
            ):
                continue
        indices.append(index)
    return indices


def parse_receipt_text(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    amount_label = re.compile(r"\b(?:amount|stake|aposta)\b", re.I)
    stake = currency = stake_index = None
    for index, line in enumerate(lines):
        if not amount_label.search(line):
            continue
        value, found_currency = ocr_labeled_amount(
            lines, index, min(len(lines), index + 3), r"\b(?:amount|stake|aposta)\b"
        )
        if value is not None:
            stake, currency, stake_index = value, found_currency, index
            break
    if stake is None or stake <= 0 or currency is None:
        raise AppError(422, "Não consegui ler stake e moeda. Envie o ticket expandido, com Amount/Aposta e a moeda visíveis.")

    event_candidates = []
    for index, line in enumerate(lines):
        event_match = EVENT_LINE_RE.search(line)
        if event_match:
            priority = 0 if event_match.group(1) else 1
            event_candidates.append((priority, abs(index - stake_index), index, line))
    if not event_candidates:
        raise AppError(422, "Não encontrei o evento no print. Expanda o ticket para mostrar os competidores.")
    _, _, event_index, event = min(event_candidates)
    event = re.sub(r"^[•·\-\s]+|[•·\-\s]+$", "", event)
    event = re.sub(r"\s+", " ", event).strip()

    lower = max(0, min(event_index, stake_index) - 8)
    upper = min(len(lines), max(event_index, stake_index) + 10)
    window = lines[lower:upper]
    status_candidates = []
    for index in range(lower, upper):
        normalized = unicodedata.normalize("NFKD", lines[index]).encode("ascii", "ignore").decode("ascii").lower()
        status_match = re.search(r"\b(won|lost|perdeu|ganhou|void|anulada|push|active|ativo|pending|pendente)\b", normalized)
        if status_match:
            status_candidates.append((abs(index - stake_index), status_match.group(1)))
    if not status_candidates:
        raise AppError(422, "Não consegui identificar se o ticket ganhou, perdeu, foi anulado ou está pendente.")
    status_word = min(status_candidates)[1]
    if status_word in ("won", "ganhou"):
        result = "won"
    elif status_word in ("lost", "perdeu"):
        result = "lost"
    elif status_word in ("void", "anulada", "push"):
        result = "void"
    else:
        result = "pending"

    odds = None
    for index in range(lower, min(stake_index + 1, upper)):
        if re.search(r"\bodds?\b", lines[index], re.I):
            value = OCR_AMOUNT_RE.search(lines[index].split(":", 1)[-1])
            if not value and index + 1 < len(lines):
                value = OCR_AMOUNT_RE.search(lines[index + 1])
            if value:
                try:
                    decimal_odds = Decimal(value.group().replace(",", "."))
                except InvalidOperation:
                    continue
                if decimal_odds.is_finite() and decimal_odds >= 1:
                    odds = format(decimal_odds, "f")

    to_win, _ = ocr_labeled_amount(window, 0, len(window), r"\bto\s+win\b")
    returned, _ = ocr_labeled_amount(window, 0, len(window), r"\breturn\b")
    net_profit = None
    if result == "lost":
        net_profit = -stake
    elif result == "void":
        net_profit = 0
    elif result == "won":
        if to_win is not None:
            net_profit = abs(to_win)
        elif returned is not None:
            net_profit = returned - stake
        else:
            raise AppError(422, "O ticket vencedor não mostra To win nem Return. Expanda os detalhes antes de tirar o print.")
        if net_profit < 0:
            raise AppError(422, "O valor de ganho do ticket vencedor não parece válido.")

    normalized_text = " ".join(lines).lower()
    house = "Casa não identificada"
    for needle, label in (
        ("betonline", "BetOnline"),
        ("sportsbet", "SportsBet"),
        ("cloudbet", "Cloudbet"),
        ("gamdom", "Gamdom"),
        ("pinnacle", "Pinnacle / PS3838"),
        ("stake.com", "Stake"),
        ("betpanda", "Betpanda"),
        ("metaspins", "MetaSpins"),
    ):
        if needle in normalized_text:
            house = label
            break

    def normalized_market(value):
        candidate = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii").lower()
        candidate = re.sub(r"[^a-z/]+", " ", candidate).strip()
        if candidate in ("vencedor", "dencedor", "winner", "moneyline", "money line"):
            return "Vencedor"
        if "handicap" in candidate or "spread" in candidate:
            return "Handicap"
        if "over/under" in candidate or candidate == "total":
            return "Total"
        return None

    market = "Resultado"
    market_index = None
    for index in range(lower, upper):
        market_name = normalized_market(lines[index])
        if market_name:
            market, market_index = market_name, index
            break
    selection = "Seleção não identificada"
    selection_index = event_index - 2 if market_index == event_index - 1 else event_index - 1
    if selection_index >= lower:
        candidate = re.sub(r"^[•·\-\s]+", "", lines[selection_index]).strip()
        candidate = re.sub(r"\b(?:daclau|vaclau)\b", "Waclaw", candidate, flags=re.I)
        candidate = re.sub(r"\bladislau\b", "Ladislav", candidate, flags=re.I)
        if candidate and not re.search(r"odds|amount|stake|aposta|status|return|to win", candidate, re.I):
            selection = candidate[:120]
    if event_index + 1 < len(lines) and "|" in lines[event_index + 1]:
        candidate = lines[event_index + 1].split("|", 1)[1].strip()
        candidate = re.sub(r"^\d+\s+", "", candidate)
        candidate = re.sub(r"\s*[+-]\d{2,4}$", "", candidate)
        if candidate:
            selection = candidate[:120]
    event = re.sub(r"\b(?:daclau|vaclau)\b", "Waclaw", event, flags=re.I)
    event = re.sub(r"\bladislau\b", "Ladislav", event, flags=re.I)
    event = re.sub(r"\bus\b", "vs", event, flags=re.I)
    return {
        "event": event[:180],
        "teams": normalized_event_parts(event),
        "house": house,
        "market": market[:120],
        "selection": selection,
        "odds": odds or "",
        "stake": stake,
        "currency": currency,
        "result": result,
        "net_profit": net_profit,
        "day": date.today().isoformat(),
    }


def parse_receipt_tickets(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    amount_labels = [
        index for index, line in enumerate(lines)
        if re.search(r"\b(?:amount|stake|aposta)\b", line, re.I)
    ]
    event_indices = event_anchor_indices(lines)
    detailed = []
    if amount_labels and event_indices:
        boundaries = [0]
        boundaries.extend(
            (previous + current) // 2 + 1
            for previous, current in zip(event_indices, event_indices[1:])
        )
        boundaries.append(len(lines))
        for label_index in amount_labels:
            event_position = min(
                range(len(event_indices)),
                key=lambda position: abs(event_indices[position] - label_index),
            )
            segment = lines[boundaries[event_position]:boundaries[event_position + 1]]
            if segment:
                detailed.append(parse_receipt_text("\n".join(segment)))
    elif amount_labels:
        detailed.append(parse_receipt_text("\n".join(lines)))

    summary_end = next(
        (index for index, line in enumerate(lines) if re.search(r"\bticket\s+number\b", line, re.I)),
        len(lines),
    )
    summary_lines = lines[:summary_end]
    headers = []
    for index, line in enumerate(summary_lines):
        normalized_line = re.sub(r"^[•·\-\s,]+", "", line)
        if re.match(r"^(?:table\s+tennis|football)\s*[-:]", normalized_line, re.I):
            headers.append(index)
    summary_amounts = []
    for line in summary_lines:
        if not re.fullmatch(r"\s*(?:USDT|USD|EUR|BRL|R\$|€|\$)\s*-?\d[\d.,]*\s*", line, re.I):
            continue
        currency = ocr_currency(line)
        amount = OCR_AMOUNT_RE.search(line)
        if currency and amount:
            summary_amounts.append((ocr_cents(amount.group()), currency))

    summaries = []
    if len(headers) == len(summary_amounts):
        for header_position, (amount, currency) in zip(headers, summary_amounts):
            if header_position + 1 >= len(summary_lines):
                continue
            label_line = summary_lines[header_position + 1]
            result_match = re.search(r"\b(won|lost|perdeu|ganhou|void|anulada|push)\b", label_line, re.I)
            if not result_match:
                continue
            result_word = result_match.group(1).lower()
            if result_word not in ("won", "ganhou"):
                continue
            header_line = re.sub(r"^[•·\-\s,]+", "", summary_lines[header_position])
            event = re.sub(
                r"^(?:table\s+tennis|football)\s*[-:]\s*(?:\d+\s*)?",
                "",
                header_line,
                flags=re.I,
            ).rstrip(".… ")
            market_label = label_line.split("-", 1)[0].strip()
            market = (
                "Vencedor" if re.search(r"moneyline|winner|vencedor", market_label, re.I)
                else "Handicap" if re.search(r"spread|handicap", market_label, re.I)
                else "Resultado"
            )
            summaries.append({
                "event": event[:180],
                "teams": normalized_event_parts(event),
                "house": "Casa não identificada",
                "market": market,
                "selection": event[:120] or "Seleção não identificada",
                "odds": "",
                "stake": None,
                "currency": currency,
                "result": "won",
                "net_profit": amount,
                "day": date.today().isoformat(),
            })

    tickets = list(detailed)
    for summary in summaries:
        if not any(matching_events(summary["event"], ticket["event"]) for ticket in detailed):
            tickets.append(summary)
    if not tickets:
        raise AppError(422, "Não encontrei tickets com evento e dados suficientes. Envie prints mais nítidos e expandidos.")
    return tickets


def password_digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ROUNDS)


def fetch_public_json(url, source):
    request = Request(url, headers={"User-Agent": "Bancadash/1.0"})
    try:
        with urlopen(request, timeout=8) as response:
            return json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError):
        raise AppError(502, "Não foi possível atualizar a cotação de " + source + ".")


def historical_rate_brl(currency, day):
    """Cotação da data para uma moeda, em reais com quatro casas (x10000)."""
    day = min(day, date.today().isoformat())
    try:
        if currency == "USDT":
            start = int(
                datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()
            )
            query = urlencode(
                {"symbol": "USDTBRL", "interval": "1d", "limit": 1, "endTime": (start + 86399) * 1000}
            )
            data = fetch_public_json(
                "https://data-api.binance.vision/api/v3/klines?" + query, "USDT/BRL"
            )
            value = Decimal(str(data[-1][4]))
        else:
            data = fetch_public_json(
                "https://api.frankfurter.dev/v1/{0}?from={1}&to=BRL".format(day, currency),
                currency + "/BRL",
            )
            value = Decimal(str(data["rates"]["BRL"]))
    except (KeyError, IndexError, TypeError, ValueError, InvalidOperation):
        raise AppError(502, "A cotação de " + currency + " para reais está incompleta.")
    if not value.is_finite() or value <= 0:
        raise AppError(502, "A cotação de " + currency + " para reais é inválida.")
    return int((value * 10000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


BRAND_FILES = {
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
    "/site.webmanifest": ("site.webmanifest", "application/manifest+json"),
    **{
        "/brand/" + name: (name, "image/png")
        for name in ("apple-touch-icon.png", "icon-192.png", "icon-512.png", "icon-maskable-512.png", "og-image.png")
    },
}


class BancadashHandler(BaseHTTPRequestHandler):
    server_version = "ARBIX/1.0"
    sys_version = ""

    @property
    def db(self):
        return self.server.db

    def log_message(self, fmt, *args):
        LOG.info("%s %s", self.client_address[0], fmt % args)

    def respond_json(self, status, value, headers=None):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        for key, item in (headers or {}).items():
            self.send_header(key, item)
        self.end_headers()
        self.wfile.write(body)

    def respond_error(self, error):
        self.respond_json(error.status, {"error": str(error)})

    def dispatch(self, operation):
        try:
            operation()
        except AppError as error:
            self.respond_error(error)
        except (sqlite3.Error, OSError):
            LOG.exception("Local request failed")
            self.respond_json(500, {"error": "Erro interno ao acessar os dados locais."})
        except Exception:
            LOG.exception("Unexpected request failure")
            self.respond_json(500, {"error": "Erro inesperado ao processar a solicitação."})

    def read_json(self):
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError:
            raise AppError(400, "Tamanho de requisição inválido.")
        if length < 0 or length > MAX_JSON_BYTES:
            raise AppError(413, "A requisição excede o limite permitido.")
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise AppError(400, "O conteúdo enviado não é um JSON válido.")
        if not isinstance(value, dict):
            raise AppError(400, "Envie um objeto JSON válido.")
        return value

    def check_same_origin(self):
        host = self.headers.get("Host", "").lower()
        hostname = host[1 : host.find("]")] if host.startswith("[") else (
            host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        )
        public = bool(DOMAIN) and host == DOMAIN
        local = not HOSTED and hostname.strip("[]") in ("127.0.0.1", "localhost", "::1")
        if not public and not local:
            raise AppError(403, "Endereço não permitido.")
        origin = self.headers.get("Origin")
        if origin and origin != ("https://" if public else "http://") + host:
            raise AppError(403, "Solicitação de outra origem não permitida.")

    def session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        item = cookie.get(COOKIE_NAME)
        return item.value if item else None

    def current_user(self):
        token = self.session_token()
        if not token:
            return None
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self.db.connection() as connection:
            row = connection.execute(
                """
                SELECT users.id, users.username
                FROM sessions JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?
                """,
                (token_hash, int(time.time())),
            ).fetchone()
        return dict(row) if row else None

    def require_user(self):
        user = self.current_user()
        if not user:
            raise AppError(401, "Entre na sua conta para continuar.")
        return user

    def set_session_cookie(self, token, max_age=SESSION_SECONDS):
        value = (
            COOKIE_NAME
            + "="
            + token
            + "; Path=/; HttpOnly; SameSite=Lax; "
            + ("Secure; " if DOMAIN else "")
            + "Max-Age="
            + str(max_age)
        )
        self.send_header("Set-Cookie", value)

    def create_session(self, user_id):
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        expires_at = int(time.time()) + SESSION_SECONDS
        with self.db.connection() as connection:
            connection.execute(
                "INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                (token_hash, user_id, expires_at),
            )
        return token

    def do_GET(self):
        self.dispatch(self._get)

    def _get(self):
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self.serve_index()
            return
        if path == "/favicon.svg":
            self.serve_favicon()
            return
        if path in BRAND_FILES:
            self.serve_brand_file(*BRAND_FILES[path])
            return
        if path in STATIC_FILES:
            self.serve_static(*STATIC_FILES[path])
            return
        page = institucional.render(path)
        if page is not None:
            self.send_page(page)
            return
        if path == "/api/my-data":
            self.export_data(self.require_user())
            return
        if path == "/api/auth":
            user = self.current_user()
            self.respond_json(
                200,
                {
                    "username": user["username"] if user else None,
                    "canClaim": False,
                    "claimOpen": False,
                },
            )
            return
        if path == "/api/ledger":
            self.get_ledger(self.require_user())
            return
        if path == "/api/exchange-rates":
            self.get_exchange_rates()
            return
        if path == "/api/eur-brl":
            self.get_eur_brl()
            return
        if path == "/api/market-quotes":
            self.respond_json(200, self.server.get_market_quotes())
            return
        if path.startswith("/api/entry-print/"):
            self.get_print(self.require_user(), path)
            return
        raise AppError(404, "Página não encontrada.")

    def serve_index(self):
        path = os.path.join(ROOT, "index.html")
        try:
            with open(path, "rb") as source:
                body = source.read()
        except OSError:
            raise AppError(500, "O arquivo index.html não foi encontrado.")
        # As prévias de compartilhamento exigem endereço absoluto.
        origin = "https://" + DOMAIN if DOMAIN else ""
        body = body.replace(b"__ORIGIN__", origin.encode("utf-8"))
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self' https://api.frankfurter.app; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def send_page(self, body, content_type="text/html; charset=utf-8"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def serve_static(self, name, content_type):
        with open(os.path.join(ROOT, name), "rb") as source:
            self.send_page(source.read(), content_type)

    def export_data(self, user):
        """Cópia dos dados do próprio usuário (LGPD). Somente leitura."""
        queries = {
            "conta": "SELECT username, created_at FROM users WHERE id = ?",
            "configuracoes": "SELECT key, cents FROM settings WHERE user_id = ?",
            "lancamentos": "SELECT * FROM movements WHERE user_id = ? ORDER BY day, created_at",
            "casas": "SELECT * FROM houses WHERE user_id = ? ORDER BY name, account",
            "prints": "SELECT id, movement_id, name, content_type, created_at FROM entry_prints WHERE user_id = ? ORDER BY created_at",
        }
        with self.db.connection() as connection:
            data = {
                key: [dict(row) for row in connection.execute(query, (user["id"],))]
                for key, query in queries.items()
            }
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="arbix-meus-dados.json"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def serve_favicon(self):
        try:
            with open(os.path.join(ROOT, "favicon.svg"), "rb") as source:
                body = source.read()
        except OSError:
            raise AppError(500, "O arquivo favicon.svg não foi encontrado.")
        self.send_response(200)
        self.send_header("Content-Type", "image/svg+xml")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def serve_brand_file(self, name, content_type):
        try:
            with open(os.path.join(ROOT, "brand", name), "rb") as source:
                body = source.read()
        except OSError:
            raise AppError(404, "Página não encontrada.")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def get_ledger(self, user):
        with self.db.connection() as connection:
            settings = {
                row["key"]: row["cents"]
                for row in connection.execute(
                    "SELECT key, cents FROM settings WHERE user_id = ?", (user["id"],)
                )
            }
            movements = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT m.*,
                        (SELECT COUNT(*) FROM entry_prints p
                         WHERE p.user_id = m.user_id AND p.movement_id = m.id) AS print_count
                    FROM movements m
                    WHERE m.user_id = ?
                    ORDER BY m.day DESC, m.created_at DESC
                    """,
                    (user["id"],),
                )
            ]
            houses = [
                dict(row)
                for row in connection.execute(
                    "SELECT id, name, account, address FROM houses WHERE user_id = ? ORDER BY name, account",
                    (user["id"],),
                )
            ]
        self.respond_json(
            200,
            {
                "username": user["username"],
                "owner": True,
                "settings": settings,
                "movements": movements,
                "houses": houses,
            },
        )

    def get_exchange_rates(self):
        request = Request(
            "https://api.frankfurter.app/latest?from=EUR&to=USD,BRL",
            headers={"User-Agent": "Bancadash/1.0"},
        )
        try:
            with urlopen(request, timeout=8) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError):
            raise AppError(502, "Não foi possível consultar a cotação de referência.")
        rates = data.get("rates", {})
        if (
            not isinstance(rates, dict)
            or not all(key in rates for key in ("USD", "BRL"))
            or any(
                not isinstance(rates[key], (int, float))
                or not math.isfinite(rates[key])
                or rates[key] <= 0
                for key in ("USD", "BRL")
            )
        ):
            raise AppError(502, "A resposta de cotação está incompleta.")
        self.respond_json(
            200,
            {"date": data.get("date"), "rates": {"EUR": 1, "USD": rates["USD"], "BRL": rates["BRL"]}},
        )

    def get_eur_brl(self):
        query = parse_qs(urlsplit(self.path).query)
        today = date.today().isoformat()
        day = checked_day(query.get("day", [today])[0])
        if day >= today:
            # Hoje (ou data futura): cotação comercial do momento.
            try:
                data = fetch_public_json(
                    "https://economia.awesomeapi.com.br/json/last/EUR-BRL", "EUR/BRL"
                )
                quote_data = data["EURBRL"]
                rate = float(quote_data["bid"])
                quoted_at = str(quote_data["create_date"])
                if math.isfinite(rate) and rate > 0:
                    self.respond_json(
                        200, {"rate": rate, "date": quoted_at, "source": "AwesomeAPI"}
                    )
                    return
            except (AppError, OSError, KeyError, TypeError, ValueError):
                LOG.warning("AwesomeAPI indisponível; usando a referência do BCE")
        # Datas passadas, ou reserva caso a cotação do momento falhe.
        data = fetch_public_json(
            "https://api.frankfurter.dev/v1/{0}?from=EUR&to=BRL".format(min(day, today)),
            "EUR/BRL",
        )
        try:
            rate = float(data["rates"]["BRL"])
            quoted_at = date.fromisoformat(data["date"]).isoformat()
        except (KeyError, TypeError, ValueError):
            raise AppError(502, "A resposta de cotação está incompleta.")
        if not math.isfinite(rate) or rate <= 0:
            raise AppError(502, "A cotação recebida é inválida.")
        self.respond_json(
            200, {"rate": rate, "date": quoted_at, "source": "Banco Central Europeu"}
        )

    def do_POST(self):
        self.dispatch(self._post)

    def _post(self):
        self.check_same_origin()
        path = urlsplit(self.path).path
        if path in ("/api/auth/login", "/api/auth/register"):
            payload = self.read_json()
            self.authenticate(path.rsplit("/", 1)[1], payload)
            return
        if path == "/api/auth/logout":
            self.logout()
            return
        user = self.require_user()
        if path == "/api/ledger":
            self.update_ledger(user, self.read_json())
            return
        if path == "/api/ocr-ticket":
            self.ocr_ticket(user)
            return
        raise AppError(404, "Página não encontrada.")

    def ocr_ticket(self, user):
        del user
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].lower()
        suffixes = {
            "image/png": (".png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
            "image/jpeg": (".jpg", lambda data: data.startswith(b"\xff\xd8\xff")),
            "image/webp": (
                ".webp",
                lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP",
            ),
        }
        if content_type not in suffixes:
            raise AppError(415, "Envie um print PNG, JPG ou WebP.")
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError:
            raise AppError(400, "Tamanho de arquivo inválido.")
        if length <= 0 or length > MAX_PRINT_BYTES:
            raise AppError(413, "Cada print deve ter até 5 MB.")
        image = self.rfile.read(length)
        if len(image) != length:
            raise AppError(400, "O arquivo do print foi recebido incompleto.")
        suffix, validate_image = suffixes[content_type]
        if not validate_image(image):
            raise AppError(415, "O conteúdo do arquivo não corresponde ao formato de imagem informado.")
        swift = shutil.which("swift")
        tesseract = shutil.which("tesseract")
        if not swift and not tesseract:
            raise AppError(503, "A leitura de prints requer Swift (macOS) ou Tesseract.")
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix) as source:
                source.write(image)
                source.flush()
                process = subprocess.run(
                    [swift, os.path.join(ROOT, "ocr.swift"), source.name]
                    if swift
                    else [tesseract, source.name, "stdout", "--psm", "6"],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
        except subprocess.TimeoutExpired:
            raise AppError(504, "A leitura do print demorou demais. Tente uma imagem menor.")
        except OSError:
            LOG.exception("Local ticket OCR could not be started")
            raise AppError(503, "Não foi possível iniciar o OCR local.")
        if process.returncode != 0:
            LOG.error("Local ticket OCR failed: %s", process.stderr[:1000])
            raise AppError(422, "Não consegui ler o print. Envie uma imagem mais nítida e com o ticket expandido.")
        try:
            response = (
                json.loads(process.stdout)
                if swift
                else {"lines": process.stdout.splitlines()}
            )
        except json.JSONDecodeError:
            LOG.error("Local ticket OCR returned invalid JSON")
            raise AppError(502, "O OCR local retornou uma resposta inválida.")
        lines = response.get("lines") if isinstance(response, dict) else None
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise AppError(502, "O OCR local não retornou o texto esperado.")
        self.respond_json(200, {"tickets": parse_receipt_tickets("\n".join(lines))})

    def authenticate(self, mode, payload):
        username = payload.get("username")
        password = payload.get("password")
        if not isinstance(username, str) or not USERNAME_RE.fullmatch(username):
            raise AppError(400, "Use de 3 a 32 caracteres: letras sem acento, números, ponto, hífen ou sublinhado.")
        if not isinstance(password, str) or not 1 <= len(password) <= 128:
            raise AppError(400, "Informe uma senha válida.")
        if mode == "register" and len(password) < 10:
            raise AppError(400, "A senha deve ter pelo menos 10 caracteres.")
        username_key = username.lower()
        if mode == "register" and not SIGNUP_OPEN:
            raise AppError(403, "O cadastro está fechado.")
        # Atrás do Caddy, o endereço real do visitante vem neste cabeçalho.
        client = self.client_address[0]
        if HOSTED:
            client = self.headers.get("X-Real-IP") or self.headers.get(
                "X-Forwarded-For", client
            ).split(",")[-1].strip()
        if login_attempts(client) >= LOGIN_MAX_FAILURES:
            raise AppError(429, "Muitas tentativas. Aguarde 15 minutos.")
        if mode == "register":
            user_id = str(uuid.uuid4())
            salt = secrets.token_bytes(16)
            digest = password_digest(password, salt)
            try:
                with self.db.connection() as connection:
                    connection.execute(
                        """
                        INSERT INTO users(id, username, username_key, password_salt, password_hash, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (user_id, username, username_key, salt, digest, now_text()),
                    )
            except sqlite3.IntegrityError:
                raise AppError(409, "Esse nome de usuário já está em uso.")
        else:
            with self.db.connection() as connection:
                row = connection.execute(
                    """
                    SELECT id, password_salt, password_hash FROM users WHERE username_key = ?
                    """,
                    (username_key,),
                ).fetchone()
            if not row or not hmac.compare_digest(
                password_digest(password, row["password_salt"]), row["password_hash"]
            ):
                login_attempts(client, add=True)
                raise AppError(401, "Usuário ou senha incorretos.")
            user_id = row["id"]
        token = self.create_session(user_id)
        with self.db.connection() as connection:
            user = connection.execute(
                "SELECT username FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        body = json.dumps(
            {"username": user["username"], "canClaim": False, "claimOpen": False},
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.set_session_cookie(token)
        self.end_headers()
        self.wfile.write(body)

    def logout(self):
        token = self.session_token()
        if token:
            token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
            with self.db.connection() as connection:
                connection.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
        self.respond_json(
            200,
            {"ok": True},
            headers={
                "Set-Cookie": COOKIE_NAME
                + "=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
            },
        )

    def update_ledger(self, user, payload):
        action = payload.get("action")
        if action == "setting":
            self.save_setting(user, payload)
        elif action == "rate":
            day = checked_day(payload.get("day"))
            rate = checked_cents(payload.get("rate"), "cotação", 1, 1000000)
            self.upsert_setting(user["id"], "fx:" + day, rate)
        elif action == "movement":
            self.save_movement(user, payload)
        elif action == "delete":
            movement_id = checked_id(payload.get("id"), "lançamento")
            with self.db.connection() as connection:
                cursor = connection.execute(
                    "DELETE FROM movements WHERE id = ? AND user_id = ?",
                    (movement_id, user["id"]),
                )
                if cursor.rowcount == 0:
                    raise AppError(404, "Lançamento não encontrado.")
        elif action == "settle-entry":
            self.settle_entry(user, payload, "settled")
        elif action == "reopen-entry":
            self.settle_entry(user, payload, "pending")
        elif action == "house":
            self.save_house(user, payload)
        elif action == "delete-house":
            house_id = checked_id(payload.get("id"), "casa")
            with self.db.connection() as connection:
                cursor = connection.execute(
                    "DELETE FROM houses WHERE id = ? AND user_id = ?",
                    (house_id, user["id"]),
                )
                if cursor.rowcount == 0:
                    raise AppError(404, "Casa não encontrada.")
        else:
            raise AppError(400, "Ação não reconhecida.")
        self.respond_json(200, {"ok": True})

    def upsert_setting(self, user_id, key, cents):
        with self.db.connection() as connection:
            connection.execute(
                """
                INSERT INTO settings(user_id, key, cents) VALUES (?, ?, ?)
                ON CONFLICT(user_id, key) DO UPDATE SET cents = excluded.cents
                """,
                (user_id, key, cents),
            )

    def save_setting(self, user, payload):
        key = payload.get("key")
        if not isinstance(key, str):
            raise AppError(400, "Informe uma configuração válida.")
        if key == "initial":
            pass
        elif MONTH_RE.fullmatch(key):
            checked_month(key)
        elif key.startswith("goal:") and MONTH_RE.fullmatch(key[5:]):
            key = "goal:" + checked_month(key[5:])
        elif key.startswith("profit-adjustment:") and DAY_RE.fullmatch(key[18:]):
            checked_day(key[18:])
        else:
            raise AppError(400, "Essa configuração não é permitida.")
        cents = checked_cents(payload.get("cents"), "configuração")
        self.upsert_setting(user["id"], key, cents)

    def projected_profit(self, user_id, day, currency, legs, eur_rate=None):
        """Lucro projetado na moeda da entrada, ou None se faltarem dados.

        A cotação salva em cada aposta tem prioridade; sem ela, vale a do euro
        salva para o dia e, por último, a referência de mercado da data.
        """
        if eur_rate is None:
            with self.db.connection() as connection:
                row = connection.execute(
                    "SELECT cents FROM settings WHERE user_id = ? AND key = ?",
                    (user_id, "fx:" + day),
                ).fetchone()
            eur_rate = row["cents"] if row else None
        rates = {"BRL": 10000}
        if eur_rate:
            rates["EUR"] = eur_rate

        def rate_for(leg):
            code = leg.get("currency") or "BRL"
            if code != "BRL" and leg.get("rate_brl"):
                return leg["rate_brl"]
            if code not in rates:
                rates[code] = historical_rate_brl(code, day)
            return rates[code]

        calculation = calculate_surebet(legs, rate_for)
        if not calculation:
            return None
        projected = calculation["projected_brl"]
        if currency == "EUR":
            # O painel converte esta coluna com a cotação do euro do dia.
            if not eur_rate:
                return None
            projected = int(
                (Decimal(projected) * 10000 / Decimal(eur_rate)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
        return projected

    def save_movement(self, user, payload):
        movement_id = checked_id(payload.get("id"), "lançamento")
        day = checked_day(payload.get("day"))
        kind = payload.get("kind")
        if not isinstance(kind, str) or kind not in ALLOWED_KINDS:
            raise AppError(400, "Tipo de lançamento inválido.")
        description = bounded_text(payload.get("description"), "a descrição", 180, True)
        surebet_payload = payload.get("surebet")
        is_surebet_workflow = (
            isinstance(surebet_payload, dict)
            and surebet_payload.get("workflow") == "surebet-v1"
        )
        amount = (
            None
            if is_surebet_workflow
            else checked_cents(payload.get("amount"), "valor", 1)
        )
        previous = None
        with self.db.connection() as connection:
            previous = connection.execute(
                "SELECT currency, amount_currency, settled_day, status, profit, projected FROM movements WHERE id = ? AND user_id = ?",
                (movement_id, user["id"]),
            ).fetchone()
        rate_to_save = None
        settled_day = None
        if kind == "entry":
            requested_status = payload.get("status", "settled")
            if requested_status not in ("settled", "pending"):
                raise AppError(400, "Status da entrada inválido.")
            status = "pending" if is_surebet_workflow else requested_status
            legs = self.validate_legs(payload.get("legs", []))
            rate = None if is_surebet_workflow else payload.get("rate")
            if is_surebet_workflow:
                currency = amount_currency = "BRL"
                profit = 0
                projected = None
            else:
                currency = "EUR" if rate is not None else (
                    previous["currency"] if previous else "BRL"
                )
                amount_currency = previous["amount_currency"] if previous else "BRL"
                projected = payload.get("projected")
                if projected is not None:
                    projected = checked_cents(projected, "lucro projetado")
                # Em surebet o cálculo das apostas prevalece; nas demais
                # entradas, só preenche o que veio vazio.
                if legs and (surebet_payload is not None or projected is None):
                    try:
                        calculated = self.projected_profit(
                            user["id"], day, currency, legs,
                            rate if isinstance(rate, int) else None,
                        )
                    except AppError as error:
                        # Sem cotação agora: salva mesmo assim e recalcula ao concluir.
                        LOG.warning("Lucro projetado não calculado: %s", error)
                        calculated = None
                    if calculated is not None:
                        projected = calculated
                if status == "pending":
                    profit = 0
                else:
                    profit = payload.get("profit")
                    if profit is not None:
                        profit = checked_cents(profit, "lucro")
                    elif previous and previous["status"] == "settled":
                        profit = previous["profit"]
                    else:
                        if projected is None and previous:
                            projected = previous["projected"]
                        profit = checked_projected_profit(projected)
                    prior_settled_day = previous["settled_day"] if previous else None
                    settled_day = checked_day(
                        payload.get("settled_day") or prior_settled_day or day
                    )
                if currency == "EUR":
                    if rate is None:
                        raise AppError(400, "Informe a cotação do euro da entrada.")
                    rate = checked_cents(rate, "cotação", 1, 1000000)
                    rate_to_save = rate
            surebet = surebet_payload
            if surebet is not None:
                if not isinstance(surebet, dict):
                    raise AppError(400, "Os dados importados da SureBet são inválidos.")
                source = bounded_text(surebet.get("source", ""), "a fonte SureBet", 12000)
                bookmakers = bounded_text(surebet.get("bookmakers", ""), "as casas", 240)
                source_url = checked_https_url(
                    surebet.get("source_url", ""), "a oportunidade SureBet", 2000
                )
                percent = surebet.get("percent")
                if percent is not None:
                    if isinstance(percent, bool) or not isinstance(percent, (int, float)):
                        raise AppError(400, "A porcentagem da arbitragem é inválida.")
                    if not math.isfinite(percent) or abs(percent) > 100000:
                        raise AppError(400, "A porcentagem da arbitragem excede o limite.")
                surebet = {
                    "source": source,
                    "source_url": source_url,
                    "bookmakers": bookmakers,
                    "percent": percent,
                    "stake_incomplete": any(
                        leg["status"] == "confirmed" and leg.get("stake") is None
                        for leg in legs
                    ),
                }
                if is_surebet_workflow:
                    surebet["workflow"] = "surebet-v1"
                    amount = surebet_stake_total_brl(legs)
                    calculation = calculate_surebet(legs)
                    projected = (
                        calculation["projected_brl"] if calculation else None
                    )
                    realized = calculate_surebet_realized(legs)
                    if realized is not None:
                        status = "settled"
                        profit = realized
                        settled_day = checked_day(
                            payload.get("settled_day") or date.today().isoformat()
                        )
                    else:
                        status = "pending"
                        profit = 0
            else:
                surebet = None
        else:
            status = "settled"
            profit = 0
            projected = None
            currency = amount_currency = "BRL"
            legs = None
            surebet = None
            settled_day = None
        if amount is None:
            raise AppError(400, "Informe um valor válido.")
        now = now_text()
        with self.db.connection() as connection:
            if rate_to_save is not None:
                connection.execute(
                    """
                    INSERT INTO settings(user_id, key, cents) VALUES (?, ?, ?)
                    ON CONFLICT(user_id, key) DO UPDATE SET cents = excluded.cents
                    """,
                    (user["id"], "fx:" + day, rate_to_save),
                )
            existing = connection.execute(
                "SELECT created_at FROM movements WHERE id = ? AND user_id = ?",
                (movement_id, user["id"]),
            ).fetchone()
            created = existing["created_at"] if existing else now
            connection.execute(
                """
                INSERT INTO movements(
                    id, user_id, day, kind, description, amount, profit, status,
                    projected, currency, amount_currency, legs, surebet, settled_day,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    day = excluded.day, kind = excluded.kind, description = excluded.description,
                    amount = excluded.amount, profit = excluded.profit, status = excluded.status,
                    projected = excluded.projected, currency = excluded.currency,
                    amount_currency = excluded.amount_currency, legs = excluded.legs,
                    surebet = excluded.surebet, settled_day = excluded.settled_day,
                    updated_at = excluded.updated_at
                WHERE movements.user_id = excluded.user_id
                """,
                (
                    movement_id,
                    user["id"],
                    day,
                    kind,
                    description,
                    amount,
                    profit,
                    status,
                    projected,
                    currency,
                    amount_currency,
                    encode_json(legs) if legs else None,
                    encode_json(surebet) if surebet else None,
                    settled_day,
                    created,
                    now,
                ),
            )
            saved = connection.execute(
                "SELECT user_id FROM movements WHERE id = ?", (movement_id,)
            ).fetchone()
            if not saved or saved["user_id"] != user["id"]:
                raise AppError(404, "Lançamento não encontrado.")

    def validate_legs(self, legs):
        if not isinstance(legs, list) or len(legs) > 12:
            raise AppError(400, "Informe até 12 detalhes por casa.")
        result = []
        for leg in legs:
            if not isinstance(leg, dict):
                raise AppError(400, "Detalhe por casa inválido.")
            house = bounded_text(leg.get("house"), "a casa de apostas", 100, True)
            market = bounded_text(leg.get("market", ""), "o mercado", 120)
            odds = bounded_text(leg.get("odds", ""), "a odd", 12)
            currency = leg.get("currency", "BRL")
            if not isinstance(currency, str) or currency not in ALLOWED_CURRENCIES:
                raise AppError(400, "Moeda do detalhe inválida.")
            stake = leg.get("stake")
            if stake is not None:
                stake = checked_cents(stake, "valor apostado", 0)
            selection = bounded_text(leg.get("selection", ""), "o resultado", 120)
            status = leg.get("status", "legacy")
            if status not in ("planned", "confirmed", "legacy"):
                raise AppError(400, "Status da perna inválido.")
            result_status = leg.get("result", "pending")
            if result_status not in ("pending", "won", "lost", "void"):
                raise AppError(400, "Resultado da perna inválido.")
            if result_status != "pending" and status != "confirmed":
                raise AppError(400, "Só uma perna confirmada pode ter resultado.")
            net_profit = (
                None
                if leg.get("net_profit") is None
                else checked_cents(leg.get("net_profit"), "lucro líquido")
            )
            rate_brl = leg.get("rate_brl")
            if rate_brl is not None:
                rate_brl = checked_cents(rate_brl, "cotação para reais", 1, 1000000)
            rate_date = leg.get("rate_date", "")
            if rate_date:
                rate_date = checked_day(rate_date)
            url = checked_https_url(leg.get("url", ""), "a aposta", 2000)
            if status == "confirmed":
                if not market or not selection:
                    raise AppError(400, "Informe o mercado e a seleção de cada perna confirmada.")
                if stake is None:
                    if result_status != "won" or net_profit is None:
                        raise AppError(400, "Informe a stake de cada perna confirmada.")
                elif stake <= 0:
                    raise AppError(400, "Informe uma stake positiva.")
                if odds:
                    if not re.fullmatch(r"\d{1,5}(?:[.,]\d{1,6})?", odds):
                        raise AppError(400, "Informe uma odd decimal válida.")
                    try:
                        decimal_odds = Decimal(odds.replace(",", "."))
                    except InvalidOperation:
                        raise AppError(400, "Informe uma odd decimal válida.")
                    if not decimal_odds.is_finite() or decimal_odds < 1 or decimal_odds > 10000:
                        raise AppError(400, "A odd deve estar entre 1 e 10.000.")
                elif result_status == "won" and net_profit is None:
                    raise AppError(400, "Informe a odd ou o lucro líquido do ticket vencedor.")
                elif result_status not in ("won", "lost", "void"):
                    raise AppError(400, "Informe a odd para uma aposta ainda pendente.")
                if currency != "BRL" and rate_brl is None:
                    raise AppError(400, "Informe a cotação para converter a stake para reais.")
            result.append(
                {
                    "house": house,
                    "market": market,
                    "odds": odds,
                    "currency": currency,
                    "stake": stake,
                    "selection": selection,
                    "status": status,
                    "result": result_status,
                    "net_profit": net_profit,
                    "rate_brl": rate_brl,
                    "rate_date": rate_date,
                    "url": url,
                }
            )
        return result

    def settle_entry(self, user, payload, status):
        movement_id = checked_id(payload.get("id"), "entrada")
        with self.db.connection() as connection:
            row = connection.execute(
                "SELECT day, currency, legs, projected FROM movements WHERE id = ? AND user_id = ? AND kind = 'entry'",
                (movement_id, user["id"]),
            ).fetchone()
        if not row:
            raise AppError(404, "Entrada não encontrada.")
        projected = row["projected"]
        if status == "settled":
            submitted_profit = payload.get("profit")
            if submitted_profit is None:
                if projected is None and row["legs"]:
                    projected = self.projected_profit(
                        user["id"], row["day"], row["currency"], json.loads(row["legs"])
                    )
                profit = checked_projected_profit(projected)
            else:
                profit = checked_cents(submitted_profit, "lucro")
            settled_day = checked_day(payload.get("settled_day") or date.today().isoformat())
        else:
            profit = 0
            settled_day = None
        with self.db.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE movements SET status = ?, profit = ?, projected = ?, settled_day = ?, updated_at = ?
                WHERE id = ? AND user_id = ? AND kind = 'entry'
                """,
                (status, profit, projected, settled_day, now_text(), movement_id, user["id"]),
            )
            if cursor.rowcount == 0:
                raise AppError(404, "Entrada não encontrada.")

    def save_house(self, user, payload):
        house_id = checked_id(payload.get("id"), "casa")
        name = bounded_text(payload.get("name"), "o nome da casa", 100, True)
        account = bounded_text(payload.get("account"), "o nome da conta", 100, True)
        address = bounded_text(payload.get("address", ""), "o endereço", 42)
        if address and not re.fullmatch(r"0x[a-fA-F0-9]{40}", address):
            raise AppError(400, "Informe um endereço público válido ou deixe o campo vazio.")
        try:
            with self.db.connection() as connection:
                connection.execute(
                    """
                    INSERT INTO houses(id, user_id, name, account, address, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        name = excluded.name, account = excluded.account, address = excluded.address
                    WHERE houses.user_id = excluded.user_id
                    """,
                    (house_id, user["id"], name, account, address, now_text()),
                )
                saved = connection.execute(
                    "SELECT user_id FROM houses WHERE id = ?", (house_id,)
                ).fetchone()
                if not saved or saved["user_id"] != user["id"]:
                    raise AppError(404, "Casa não encontrada.")
        except sqlite3.IntegrityError:
            raise AppError(409, "Essa conta já está vinculada a essa casa.")

    def get_print(self, user, path):
        parts = [unquote(part) for part in path.split("/")]
        if len(parts) not in (4, 5) or not parts[3]:
            raise AppError(404, "Print não encontrado.")
        movement_id = checked_id(parts[3], "entrada")
        if len(parts) == 4 or parts[4] == "list":
            with self.db.connection() as connection:
                entry = connection.execute(
                    "SELECT id FROM movements WHERE id = ? AND user_id = ? AND kind = 'entry'",
                    (movement_id, user["id"]),
                ).fetchone()
                if not entry:
                    raise AppError(404, "Entrada não encontrada.")
                prints = [
                    {"id": row["id"], "name": row["name"]}
                    for row in connection.execute(
                        """
                        SELECT id, name FROM entry_prints
                        WHERE user_id = ? AND movement_id = ? ORDER BY created_at, id
                        """,
                        (user["id"], movement_id),
                    )
                ]
            self.respond_json(200, {"prints": prints})
            return
        print_id = checked_id(parts[4], "print")
        with self.db.connection() as connection:
            row = connection.execute(
                """
                SELECT p.name, p.content_type, p.data
                FROM entry_prints p JOIN movements m ON m.id = p.movement_id
                WHERE p.id = ? AND p.user_id = ? AND p.movement_id = ? AND m.kind = 'entry'
                """,
                (print_id, user["id"], movement_id),
            ).fetchone()
        if not row:
            raise AppError(404, "Print não encontrado.")
        self.send_response(200)
        self.send_header("Content-Type", row["content_type"])
        self.send_header("Content-Length", str(len(row["data"])))
        self.send_header("Content-Disposition", "inline; filename*=UTF-8''" + quote(row["name"]))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, no-store")
        self.end_headers()
        self.wfile.write(row["data"])

    def do_PUT(self):
        self.dispatch(self._put)

    def _put(self):
        self.check_same_origin()
        user = self.require_user()
        path = urlsplit(self.path).path
        parts = [unquote(part) for part in path.split("/")]
        if len(parts) != 4 or parts[1:3] != ["api", "entry-print"]:
            raise AppError(404, "Página não encontrada.")
        movement_id = checked_id(parts[3], "entrada")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise AppError(400, "Tamanho de arquivo inválido.")
        if length <= 0 or length > MAX_PRINT_BYTES:
            raise AppError(413, "Cada print deve ter até 5 MB.")
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].lower()
        if content_type not in ("image/png", "image/jpeg", "image/webp"):
            raise AppError(415, "Use uma imagem PNG, JPG ou WebP.")
        data = self.rfile.read(length)
        if len(data) != length:
            raise AppError(400, "O arquivo enviado está incompleto.")
        image_signatures = {
            "image/png": data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24,
            "image/jpeg": data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"),
            "image/webp": len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP",
        }
        if not image_signatures[content_type]:
            raise AppError(400, "O arquivo não corresponde a uma imagem PNG, JPG ou WebP válida.")
        name = unquote(self.headers.get("X-Print-Name", "print"))
        name = os.path.basename(name.replace("\\", "/")).replace("\x00", "").strip()
        name = bounded_text(name or "print", "o nome do arquivo", 180, True)
        with self.db.connection() as connection:
            entry = connection.execute(
                "SELECT id FROM movements WHERE id = ? AND user_id = ? AND kind = 'entry'",
                (movement_id, user["id"]),
            ).fetchone()
            if not entry:
                raise AppError(404, "Entrada não encontrada.")
            count = connection.execute(
                "SELECT COUNT(*) AS count FROM entry_prints WHERE user_id = ? AND movement_id = ?",
                (user["id"], movement_id),
            ).fetchone()["count"]
            if count >= 12:
                raise AppError(400, "Cada entrada pode ter até 12 prints.")
            print_id = str(uuid.uuid4())
            connection.execute(
                """
                INSERT INTO entry_prints(id, movement_id, user_id, name, content_type, data, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (print_id, movement_id, user["id"], name, content_type, data, now_text()),
            )
        self.respond_json(201, {"id": print_id, "name": name})

    def do_DELETE(self):
        self.dispatch(self._delete)

    def _delete(self):
        self.check_same_origin()
        user = self.require_user()
        parts = [unquote(part) for part in urlsplit(self.path).path.split("/")]
        if len(parts) != 5 or parts[1:3] != ["api", "entry-print"]:
            raise AppError(404, "Página não encontrada.")
        movement_id = checked_id(parts[3], "entrada")
        print_id = checked_id(parts[4], "print")
        with self.db.connection() as connection:
            cursor = connection.execute(
                """
                DELETE FROM entry_prints
                WHERE id = ? AND movement_id = ? AND user_id = ?
                """,
                (print_id, movement_id, user["id"]),
            )
            if cursor.rowcount == 0:
                raise AppError(404, "Print não encontrado.")
        self.respond_json(200, {"ok": True})


class BancadashServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, db_path=DB_PATH):
        self.db = Database(db_path)
        self.market_cache = None
        self.market_cache_lock = threading.Lock()
        super().__init__(address, BancadashHandler)

    def get_market_quotes(self):
        with self.market_cache_lock:
            if self.market_cache:
                cached_at, cached = self.market_cache
                if time.monotonic() - cached_at < 30:
                    return cached
            return self.fetch_market_quotes()

    def fetch_market_quotes(self):
        symbols = ["USDTBRL", "ETHUSDT", "BTCUSDT"]
        query = urlencode({"symbols": json.dumps(symbols, separators=(",", ":"))})
        binance_url = "https://data-api.binance.vision/api/v3/ticker/price?" + query
        binance_data = fetch_public_json(binance_url, "Binance Spot")
        if not isinstance(binance_data, list):
            raise AppError(502, "A Binance não retornou uma lista de cotações válida.")
        raw_prices = {
            row.get("symbol"): row.get("price")
            for row in binance_data
            if isinstance(row, dict)
        }
        prices = {}
        for symbol in symbols:
            try:
                value = Decimal(raw_prices[symbol])
            except (KeyError, InvalidOperation, TypeError):
                raise AppError(502, "A cotação " + symbol + " não veio completa da Binance.")
            if not value.is_finite() or value <= 0:
                raise AppError(502, "A cotação " + symbol + " recebida da Binance é inválida.")
            prices[symbol] = format(value, "f")
        binance_clock = fetch_public_json("https://data-api.binance.vision/api/v3/time", "horário da Binance")
        server_time = binance_clock.get("serverTime") if isinstance(binance_clock, dict) else None
        if isinstance(server_time, bool) or not isinstance(server_time, int) or not 100000000000 <= server_time <= 5000000000000:
            raise AppError(502, "A Binance não retornou um horário de atualização válido.")

        reference_url = "https://api.frankfurter.dev/v1/latest?from=USD&to=BRL"
        reference = fetch_public_json(reference_url, "referência USD/BRL")
        try:
            usd_brl = Decimal(str(reference["rates"]["BRL"]))
            reference_date = date.fromisoformat(reference["date"]).isoformat()
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise AppError(502, "A referência USD/BRL recebida está incompleta.")
        if not usd_brl.is_finite() or usd_brl <= 0:
            raise AppError(502, "A referência USD/BRL recebida é inválida.")

        result = {
            "source": "Binance Spot",
            "prices": prices,
            "usd_brl_reference": format(usd_brl, "f"),
            "reference_source": "Banco Central Europeu via Frankfurter",
            "reference_date": reference_date,
            "fetched_at": datetime.fromtimestamp(server_time / 1000, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        self.market_cache = (time.monotonic(), result)
        return result


def import_database(path):
    """Se houver um importar.sqlite3 ao lado do banco, ele passa a ser o banco."""
    source = os.path.join(os.path.dirname(os.path.abspath(path)), "importar.sqlite3")
    if not os.path.exists(source):
        return
    if os.path.exists(path):
        previous = sqlite3.connect(path)
        backup = sqlite3.connect(path + ".antes-" + str(int(time.time())))
        previous.backup(backup)
        backup.close()
        previous.close()
    for suffix in ("-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    os.replace(source, path)
    LOG.info("Banco importado")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    host = os.environ.get("BANCADASH_HOST", "0.0.0.0" if HOSTED else "127.0.0.1")
    port = int(os.environ.get("PORT") or os.environ.get("BANCADASH_PORT", "8000"))
    import_database(DB_PATH)
    if not HOSTED and host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Por segurança, o ARBIX aceita apenas conexões locais.")
    server = BancadashServer((host, port))
    print("ARBIX disponível em http://127.0.0.1:{0}".format(port))
    print("Banco SQLite: " + server.db.path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor encerrado.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
