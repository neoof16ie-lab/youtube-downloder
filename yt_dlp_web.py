import atexit
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import gc
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import tarfile
import threading
import time
from typing import Callable
import urllib.error
import urllib.parse
from urllib.parse import urlparse
import urllib.request
import secrets
import uuid

from flask import Flask, jsonify, make_response, render_template, render_template_string, request, send_file, session, Response
import requests
import yt_dlp

BASE_DIR = Path(__file__).resolve().parent


def _load_env_files() -> None:
    """`.env` や `.altare/env` があれば未設定の環境変数へ自動読み込みする"""
    for env_path in (BASE_DIR / ".env", BASE_DIR / ".altare" / "env"):
        if not env_path.is_file():
            continue
        try:
            text = env_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if not key or key.startswith("ALTARE"):
                continue
            if len(val) >= 2 and ((val[0] == "'" and val[-1] == "'") or (val[0] == '"' and val[-1] == '"')):
                val = val[1:-1]
            os.environ.setdefault(key, val)


_load_env_files()
app = Flask(__name__, template_folder=str(BASE_DIR))
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()
_secret_seed = os.environ.get("FLASK_SECRET_KEY", "").strip() or (
    hashlib.sha256(f"altare-admin:{ADMIN_USERNAME}:{ADMIN_PASSWORD}".encode()).hexdigest()
    if ADMIN_PASSWORD
    else secrets.token_hex(32)
)
app.secret_key = _secret_seed
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

FEATURE_FLAGS_PATH = BASE_DIR / "feature_flags.json"
_feature_lock = threading.Lock()
_feature_flags: dict[str, object] = {
    "weather_enabled": True,
    "eew_enabled": True,
    "storage_use_vpn": False,
    "storage_vpn_mode": "current",
    "storage_vpn_id": "",
    "storage_custom_proxy": "",
}


def _load_feature_flags() -> None:
    if not FEATURE_FLAGS_PATH.exists():
        return
    try:
        raw = json.loads(FEATURE_FLAGS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if "weather_enabled" in raw:
                _feature_flags["weather_enabled"] = bool(raw["weather_enabled"])
            if "eew_enabled" in raw:
                _feature_flags["eew_enabled"] = bool(raw["eew_enabled"])
            if "storage_use_vpn" in raw:
                _feature_flags["storage_use_vpn"] = bool(raw["storage_use_vpn"])
            if "storage_vpn_id" in raw:
                _feature_flags["storage_vpn_id"] = str(raw["storage_vpn_id"] or "").strip()
            if "storage_custom_proxy" in raw:
                _feature_flags["storage_custom_proxy"] = str(raw["storage_custom_proxy"] or "").strip()
            if "storage_vpn_mode" in raw:
                m = str(raw["storage_vpn_mode"] or "").strip()
                if m in ("current", "auto", "slot", "custom"):
                    _feature_flags["storage_vpn_mode"] = m
            elif _feature_flags["storage_vpn_id"]:
                _feature_flags["storage_vpn_mode"] = "slot"
    except Exception:
        pass


def _save_feature_flags() -> None:
    try:
        FEATURE_FLAGS_PATH.write_text(json.dumps(_feature_flags, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def is_weather_enabled() -> bool:
    with _feature_lock:
        return bool(_feature_flags.get("weather_enabled", True))


def is_eew_enabled() -> bool:
    with _feature_lock:
        return bool(_feature_flags.get("eew_enabled", True))


def get_storage_vpn_settings() -> tuple[bool, str, str, str]:
    with _feature_lock:
        return (
            bool(_feature_flags.get("storage_use_vpn", False)),
            str(_feature_flags.get("storage_vpn_mode", "current") or "current").strip(),
            str(_feature_flags.get("storage_vpn_id", "") or "").strip(),
            str(_feature_flags.get("storage_custom_proxy", "") or "").strip(),
        )


def set_feature_flags(
    weather_enabled: bool | None = None,
    eew_enabled: bool | None = None,
    storage_use_vpn: bool | None = None,
    storage_vpn_mode: str | None = None,
    storage_vpn_id: str | None = None,
    storage_custom_proxy: str | None = None,
) -> dict[str, object]:
    with _feature_lock:
        if weather_enabled is not None:
            _feature_flags["weather_enabled"] = bool(weather_enabled)
        if eew_enabled is not None:
            _feature_flags["eew_enabled"] = bool(eew_enabled)
        if storage_use_vpn is not None:
            _feature_flags["storage_use_vpn"] = bool(storage_use_vpn)
        if storage_vpn_mode is not None and str(storage_vpn_mode).strip() in ("current", "auto", "slot", "custom"):
            _feature_flags["storage_vpn_mode"] = str(storage_vpn_mode).strip()
        if storage_vpn_id is not None:
            _feature_flags["storage_vpn_id"] = str(storage_vpn_id).strip()
        if storage_custom_proxy is not None:
            _feature_flags["storage_custom_proxy"] = str(storage_custom_proxy).strip()
        _save_feature_flags()
        return dict(_feature_flags)


def _check_admin_credentials(username: str, password: str) -> bool:
    if not ADMIN_PASSWORD:
        return False
    u_ok = hmac.compare_digest(username.encode("utf-8"), ADMIN_USERNAME.encode("utf-8"))
    p_ok = hmac.compare_digest(password.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8"))
    return u_ok and p_ok


def _is_admin_authenticated() -> bool:
    if session.get("admin_auth") is True and ADMIN_PASSWORD:
        return True
    auth = request.authorization
    if auth and auth.username is not None and auth.password is not None:
        return _check_admin_credentials(auth.username, auth.password)
    return False


_load_feature_flags()

# ==============================================================================
# 環境変数設定
# ==============================================================================
DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR", BASE_DIR / "downloads"))
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
for _leftover in DOWNLOAD_DIR.iterdir():
    try:
        if _leftover.is_file() or _leftover.is_symlink():
            _leftover.unlink()
    except OSError:
        pass

ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*").strip() or "*"
STORAGE_TO_BASE = "https://storage.to/api"
STORAGE_TO_API_TOKEN = (
    os.environ.get("STORAGE_TOKEN")
    or os.environ.get("STORAGE_TO_API_TOKEN")
    or ""
).strip()
STORAGE_TO_EXPIRY_DAYS = 7
STORAGE_MAX_DOWNLOADS = int(os.environ.get("STORAGE_MAX_DOWNLOADS", "0"))

MAX_FILESIZE_MB = int(os.environ.get("MAX_FILESIZE_MB", "500"))
RATE_LIMIT_PER_MIN = int(os.environ.get("RATE_LIMIT_PER_MIN", "15"))
YTDLP_PROXY = os.environ.get("YTDLP_PROXY", "").strip(" \"'")
YTDLP_PROXY_DOMAINS = (
    os.environ.get("YTDLP_PROXY_DOMAINS", "").strip(" \"'") or "tver.jp"
)

COUNTRY_NAMES = {
    "JP": "🇯🇵 日本 (JP)",
    "US": "🇺🇸 アメリカ (US)",
    "NL": "🇳🇱 オランダ (NL)",
    "RO": "🇷🇴 ルーマニア (RO)",
    "PL": "🇵🇱 ポーランド (PL)",
    "SG": "🇸🇬 シンガポール (SG)",
    "CH": "🇨🇭 スイス (CH)",
    "NO": "🇳🇴 ノルウェー (NO)",
    "MX": "🇲🇽 メキシコ (MX)",
    "CA": "🇨🇦 カナダ (CA)",
}

VPN_PROFILES: dict[str, dict] = {}
_vpn_switch_lock = threading.Lock()
_active_vpn_id: str = ""
_vpn_last_status: dict[str, dict] = {}
_wireproxy_proc: subprocess.Popen | None = None
_wireproxy_bin: Path | None = None
_wireproxy_error: str = ""
_last_ping_error: str = ""
_wireproxy_logs: deque[str] = deque(maxlen=20)


# ==============================================================================
# 1. wireproxy 単一アクティブ切替 (Proton VPN 無料枠の同時1接続制限対応)
# ==============================================================================
def _ensure_wireproxy_binary() -> Path:
    global _wireproxy_bin
    if _wireproxy_bin and _wireproxy_bin.exists():
        return _wireproxy_bin

    wireproxy_bin = BASE_DIR / "wireproxy"
    if not wireproxy_bin.exists():
        machine = platform.machine().lower()
        arch = "arm64" if machine in ("aarch64", "arm64") else "amd64"
        url = f"https://github.com/windtf/wireproxy/releases/latest/download/wireproxy_linux_{arch}.tar.gz"
        archive_path = Path("/tmp/wireproxy.tar.gz")
        print(f"[boot] downloading wireproxy ({arch}) from {url}", flush=True)
        urllib.request.urlretrieve(url, archive_path)
        with tarfile.open(archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                if member.name.endswith("wireproxy") and member.isfile():
                    src = tf.extractfile(member)
                    if src is not None:
                        wireproxy_bin.write_bytes(src.read())
                        break
        archive_path.unlink(missing_ok=True)
        if not wireproxy_bin.exists():
            raise RuntimeError("wireproxy binary not found inside downloaded archive")
        wireproxy_bin.chmod(0o755)
    _wireproxy_bin = wireproxy_bin
    return wireproxy_bin


def _extract_vpn_label(raw: str, fallback: str) -> str:
    m = re.search(r"JP-FREE#\d+|(?:[A-Z]{2}-FREE#\d+)", raw)
    if m:
        return m.group(0)
    m2 = re.search(r"\[Peer\]\s*#\s*([^\r\n]+)", raw)
    if m2:
        lbl = m2.group(1).strip().split()[0]
        if lbl:
            return lbl
    return fallback


def _extract_country_code(label: str, slot_id: str) -> str:
    env_cc = os.environ.get(f"WIREPROXY_COUNTRY_{slot_id}", "").strip().upper()
    if env_cc:
        return env_cc
    m = re.match(r"^([A-Z]{2})(?:-|_|\b)", label.upper())
    if m:
        return m.group(1)
    return "OTHER"


def _normalize_wg_conf(raw: str, socks_port: int = 1080) -> str:
    val = raw.replace("\\n", "\n").strip()
    idx = val.find("[Interface]")
    if idx != -1:
        val = val[idx:]
    for sec in ("[Interface]", "[Peer]", "[Socks5]"):
        val = re.sub(rf"\s*{re.escape(sec)}\s*", f"\n{sec}\n", val)
    for token in (
        "PrivateKey", "Address", "DNS", "MTU",
        "PublicKey", "AllowedIPs", "Endpoint",
        "PersistentKeepalive", "PresharedKey", "BindAddress",
    ):
        prefix = r"(?<!Bind)" if token == "Address" else ""
        val = re.sub(rf"\s*{prefix}(?={re.escape(token)}\s*=)", "\n", val)
    lines = [ln.strip() for ln in val.splitlines() if ln.strip() and not ln.strip().startswith("#")]

    cleaned: list[str] = []
    skip_socks = False
    for ln in lines:
        if ln.startswith("["):
            skip_socks = ln.lower().startswith("[socks5]")
        if not skip_socks:
            cleaned.append(ln)

    cleaned.append("[Socks5]")
    cleaned.append(f"BindAddress = 127.0.0.1:{socks_port}")
    return "\n".join(cleaned) + "\n"


def _ping_level_info(ping_ms: int | None) -> tuple[int, str, str]:
    if ping_ms is None:
        return 1, "接続不可", "#ef4444"
    if ping_ms < 150:
        return 5, "極速", "#22c55e"
    if ping_ms < 350:
        return 4, "速い", "#84cc16"
    if ping_ms < 700:
        return 3, "普通", "#eab308"
    if ping_ms < 1500:
        return 2, "遅い", "#f97316"
    return 1, "非常に遅い", "#ef4444"


def _measure_active_ping(attempts: int = 2, timeout: float = 6.0) -> int | None:
    global _last_ping_error
    for attempt in range(attempts):
        start = time.perf_counter()
        try:
            resp = requests.get(
                "https://www.google.com/generate_204",
                proxies={"http": "socks5h://127.0.0.1:1080", "https": "socks5h://127.0.0.1:1080"},
                timeout=timeout,
            )
            if resp.status_code < 500:
                _last_ping_error = ""
                return max(1, int((time.perf_counter() - start) * 1000))
            _last_ping_error = f"HTTP {resp.status_code}"
        except Exception as e:
            _last_ping_error = f"{type(e).__name__}: {e}"
            if attempt + 1 < attempts:
                time.sleep(1.0)
    return None


def _record_vpn_status(vpn_id: str, ping_ms: int | None) -> dict:
    level, status_text, color = _ping_level_info(ping_ms)
    if ping_ms is None:
        logs_joined = " ".join(_wireproxy_logs)
        if "Received handshake response" not in logs_joined:
            status_text = "接続不可(鍵/応答なし)"
        else:
            status_text = "接続不可(DNS/通信不可)"
    entry = {
        "ping_ms": ping_ms,
        "level": level,
        "status_text": status_text,
        "color": color,
        "checked_at": int(time.time()),
    }
    if vpn_id:
        _vpn_last_status[vpn_id] = entry
    return entry


def switch_wireproxy(vpn_id: str) -> None:
    """指定された vpn_id の wireproxy のみを 127.0.0.1:1080 で起動する"""
    global _active_vpn_id, _wireproxy_proc, _wireproxy_error, YTDLP_PROXY

    if not VPN_PROFILES:
        return
    if vpn_id not in VPN_PROFILES:
        vpn_id = next(iter(VPN_PROFILES))

    with _vpn_switch_lock:
        if (
            _active_vpn_id == vpn_id
            and _wireproxy_proc is not None
            and _wireproxy_proc.poll() is None
        ):
            return

        if _wireproxy_proc is not None:
            try:
                _wireproxy_proc.terminate()
                _wireproxy_proc.wait(timeout=3)
            except Exception:
                try:
                    _wireproxy_proc.kill()
                except Exception:
                    pass
            _wireproxy_proc = None

        prof = VPN_PROFILES[vpn_id]
        bin_path = _ensure_wireproxy_binary()
        runtime_conf = Path("/tmp/wireproxy_active.conf")
        runtime_conf.write_text(prof["wg_conf"], encoding="utf-8")

        print(f"[vpn] switching to {prof['label']} (slot {vpn_id})", flush=True)
        proc = subprocess.Popen(
            [str(bin_path), "-c", str(runtime_conf)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        _wireproxy_proc = proc
        _active_vpn_id = vpn_id

        def _drain(p=proc, lbl=prof["label"]) -> None:
            if not p.stdout:
                return
            for line in p.stdout:
                _wireproxy_logs.append(f"[{lbl}] {line.rstrip()}")

        threading.Thread(target=_drain, daemon=True).start()

        # 127.0.0.1:1080 が開くまで最大 4秒待機
        for _ in range(20):
            if proc.poll() is not None:
                _wireproxy_error = f"wireproxy[{vpn_id}] exited ({proc.returncode})"
                return
            try:
                with socket.create_connection(("127.0.0.1", 1080), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.2)

        time.sleep(1.5)  # WireGuard 初回ハンドシェイク余裕
        _wireproxy_error = ""
        YTDLP_PROXY = "socks5h://127.0.0.1:1080"


def init_vpn_profiles() -> None:
    global _wireproxy_error

    raw_configs: list[tuple[str, str]] = []
    base_env = os.environ.get("WIREPROXY_CONF", "").strip()
    if base_env and not os.environ.get("WIREPROXY_CONF_1", "").strip():
        raw_configs.append(("1", base_env))

    for i in range(1, 101):
        val = os.environ.get(f"WIREPROXY_CONF_{i}", "").strip()
        if val:
            if "[Interface]" not in val:
                conf_path = Path(val).expanduser()
                if conf_path.is_file():
                    val = conf_path.read_text(encoding="utf-8").strip()
            raw_configs.append((str(i), val))

    if not raw_configs:
        file_conf_path = BASE_DIR / "proton.conf"
        if file_conf_path.exists():
            raw_configs.append(("1", file_conf_path.read_text(encoding="utf-8").strip()))

    if not raw_configs:
        _wireproxy_error = "WIREPROXY_CONF も proton.conf も見つかりません"
        return

    country_counters: dict[str, int] = {}
    for slot_id, raw_conf in raw_configs:
        raw_label = _extract_vpn_label(raw_conf, f"SERVER-{slot_id}")
        country = _extract_country_code(raw_label, slot_id)
        country_counters[country] = country_counters.get(country, 0) + 1
        default_label = f"{country}-{country_counters[country]}"
        label = os.environ.get(f"WIREPROXY_NAME_{slot_id}", "").strip() or default_label
        VPN_PROFILES[slot_id] = {
            "id": slot_id,
            "label": label,
            "country": country,
            "country_name": COUNTRY_NAMES.get(country, f"🌐 その他 ({country})"),
            "wg_conf": _normalize_wg_conf(raw_conf, 1080),
        }

    atexit.register(lambda: _wireproxy_proc.terminate() if _wireproxy_proc else None)
    first_id = next(iter(VPN_PROFILES))
    switch_wireproxy(first_id)

    def _boot_failover() -> None:
        ping = _measure_active_ping(attempts=1, timeout=4.0)
        _record_vpn_status(first_id, ping)
        if ping is None:
            select_country_with_failover(first_id)

    threading.Thread(target=_boot_failover, daemon=True).start()


try:
    init_vpn_profiles()
except Exception as boot_exc:
    _wireproxy_error = str(boot_exc)
    print(f"[boot] wireproxy init failed: {boot_exc}", flush=True)


# ==============================================================================
# 2. P2P地震情報・緊急地震速報モニター (/eew, /api/eew)
# ==============================================================================
P2P_WS_URL = "wss://api.p2pquake.net/v2/ws"
P2P_REST_URL = "https://api.p2pquake.net/v2/history?codes=551&codes=556&limit=10"
EEW_POLL_INTERVAL_SEC = 3

SHINDO_MAP = {
    -1: "不明",
    10: "1",
    20: "2",
    30: "3",
    40: "4",
    45: "5弱",
    50: "5強",
    55: "6弱",
    60: "6強",
    70: "7",
}

TSUNAMI_MAP = {
    "None": "この地震による津波の心配はありません",
    "Unknown": "津波の有無は不明",
    "Checking": "津波の有無を調査中",
    "NonEffective": "若干の海面変動（被害の心配なし）",
    "Watch": "津波注意報が発表されています",
    "Warning": "津波警報が発表されています",
    "MajorWarning": "大津波警報が発表されています",
}

_eew_lock = threading.Lock()
_eew_events: deque[dict] = deque(maxlen=30)
_eew_seen_ids: set[str] = set()
_eew_started = False
_eew_running = False
_eew_mode = "starting"

EEW_HTML = r"""<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>緊急地震速報・地震情報モニター</title>
  <link rel="icon" type="image/svg+xml" href="./favicon.svg?v=3" />
  <style>
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Hiragino Sans", "Noto Sans JP", sans-serif;
      background: #0f172a;
      color: #f1f5f9;
      padding: 2rem 1rem;
    }
    .wrap { max-width: 780px; margin: 0 auto; }
    .top { display: flex; justify-content: space-between; align-items: center; gap: 1rem; flex-wrap: wrap; margin-bottom: 1.25rem; }
    h1 { margin: 0; font-size: 1.45rem; }
    .badge { font-size: 0.8rem; color: #93c5fd; background: rgba(59,130,246,0.15); border: 1px solid rgba(59,130,246,0.35); padding: 0.25rem 0.7rem; border-radius: 999px; }
    .item {
      background: #1e293b;
      border: 1px solid #334155;
      border-radius: 12px;
      padding: 1rem 1.25rem;
      margin-bottom: 0.85rem;
    }
    .item.eew { border-color: #ef4444; background: rgba(127, 29, 29, 0.35); }
    .item.high { border-color: #f97316; }
    .title { font-weight: 700; font-size: 1.05rem; margin-bottom: 0.3rem; }
    .meta { color: #cbd5e1; font-size: 0.9rem; }
    .back { color: #60a5fa; text-decoration: none; font-size: 0.9rem; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <div>
        <h1>地震情報・緊急地震速報モニター</h1>
        <a class="back" href="/">← 動画ダウンローダーへ戻る</a>
        <a class="back" href="/admin" style="margin-left:0.9rem;">⚙ 管理設定</a>
      </div>
      <span id="mode-badge" class="badge">接続中...</span>
    </div>
    <div id="list">読み込み中...</div>
  </div>
  <script>
    async function refresh() {
      try {
        const res = await fetch("/api/eew");
        const data = await res.json();
        const stateLabel = data.enabled === false ? "停止中" : data.mode;
        document.getElementById("mode-badge").textContent = `${stateLabel} / 更新: ${new Date().toLocaleTimeString()}`;
        const list = document.getElementById("list");
        if (data.enabled === false) {
          list.innerHTML = "<p>地震モニターは管理者設定により現在オフになっています。</p>";
          return;
        }
        if (!data.events.length) {
          list.innerHTML = "<p>受信済みの地震情報はありません。</p>";
          return;
        }
        list.innerHTML = data.events.map(ev => {
          const cls = ev.code === 556 && !ev.cancelled ? "item eew" : (ev.max_scale >= 45 ? "item high" : "item");
          return `<div class="${cls}">
            <div class="title">${ev.headline}</div>
            <div class="meta">${ev.detail}</div>
          </div>`;
        }).join("");
      } catch (e) {}
    }
    refresh();
    setInterval(refresh, 3000);
  </script>
</body>
</html>
"""


def _eew_parse_event(item: dict) -> dict | None:
    code = item.get("code")
    if code not in (551, 556):
        return None

    eq = item.get("earthquake", {})
    hypo = eq.get("hypocenter", {})
    epi_name = hypo.get("name") or "調査中"
    mag = hypo.get("magnitude", -1)
    depth = hypo.get("depth", -1)
    mag_str = f"M{mag:.1f}" if isinstance(mag, (int, float)) and mag >= 0 else "M不明"
    depth_str = "ごく浅い" if depth == 0 else (f"{depth}km" if depth > 0 else "不明")

    if code == 556:
        cancelled = bool(item.get("cancelled", False))
        origin_time = eq.get("originTime") or item.get("time", "---")
        areas = item.get("areas", [])
        max_scale = max([max(int(a.get("scaleTo", 0)), int(a.get("scaleFrom", 0))) for a in areas] or [0])
        if cancelled:
            return {
                "id": item.get("id", ""),
                "code": 556,
                "cancelled": True,
                "time": origin_time,
                "max_scale": 0,
                "headline": f"[緊急地震速報 取消] {origin_time}",
                "detail": "先ほどの緊急地震速報は取り消されました。",
            }
        return {
            "id": item.get("id", ""),
            "code": 556,
            "cancelled": False,
            "time": origin_time,
            "max_scale": max_scale,
            "headline": f"緊急地震速報（警報） {origin_time} / {epi_name} 予想最大震度{SHINDO_MAP.get(max_scale, '不明')}",
            "detail": f"規模: {mag_str} / 深さ: {depth_str}",
        }

    eq_time = eq.get("time") or item.get("time", "---")
    max_scale = int(eq.get("maxScale", -1))
    tsunami = TSUNAMI_MAP.get(eq.get("domesticTsunami", "None"), "情報なし")
    return {
        "id": item.get("id", ""),
        "code": 551,
        "cancelled": False,
        "time": eq_time,
        "max_scale": max_scale,
        "headline": f"[地震情報] {eq_time} / {epi_name} 最大震度{SHINDO_MAP.get(max_scale, '不明')}",
        "detail": f"規模: {mag_str} / 深さ: {depth_str} / {tsunami}",
    }


_scratch_eq_queue: deque[str] = deque(maxlen=20)
_scratch_eq_cond = threading.Condition()


def _encode_scratch_eq(parsed: dict, item: dict) -> str:
    code = int(parsed.get("code") or 0)
    cancelled = bool(parsed.get("cancelled", False))
    kind = "9" if cancelled else ("1" if code == 556 else "2")

    max_scale = int(parsed.get("max_scale", -1))
    scale_str = f"{max(0, min(99, max_scale)):02d}" if max_scale >= 0 else "00"

    hypo = (item.get("earthquake") or {}).get("hypocenter") or {}
    mag = hypo.get("magnitude", -1)
    mag_str = f"{max(0, min(99, int(round(float(mag) * 10)))):02d}" if isinstance(mag, (int, float)) and mag >= 0 else "00"

    depth = hypo.get("depth", -1)
    if isinstance(depth, (int, float)) and depth == 0:
        depth_str = "000"
    elif isinstance(depth, (int, float)) and depth > 0:
        depth_str = f"{max(1, min(998, int(depth))):03d}"
    else:
        depth_str = "999"

    digits_time = re.sub(r"\D", "", str(parsed.get("time") or ""))
    time_str = (digits_time + "0" * 14)[:14]
    return f"{kind}{scale_str}{mag_str}{depth_str}{time_str}"


def _enqueue_scratch_eq(parsed: dict, item: dict) -> None:
    if not (
        os.environ.get("TURBOWARP_PROJECT_ID", "").strip()
        or os.environ.get("TURBOWARP_EQ_PROJECT_ID", "").strip()
        or os.environ.get("SCRATCH_PROJECT_ID", "").strip()
        or os.environ.get("SCRATCH_EQ_PROJECT_ID", "").strip()
    ):
        return
    encoded = _encode_scratch_eq(parsed, item)
    with _scratch_eq_cond:
        _scratch_eq_queue.append(encoded)
        _scratch_eq_cond.notify_all()


def _eew_record_item(item: dict, notify_scratch: bool = True) -> None:
    if not is_eew_enabled():
        return
    qid = item.get("id")
    with _eew_lock:
        if qid and qid in _eew_seen_ids:
            return
        parsed = _eew_parse_event(item)
        if not parsed:
            return
        if qid:
            _eew_seen_ids.add(qid)
            if len(_eew_seen_ids) > 200:
                _eew_seen_ids.clear()
        _eew_events.appendleft(parsed)
    if notify_scratch:
        _enqueue_scratch_eq(parsed, item)


def _eew_fetch_history() -> list[dict]:
    req = urllib.request.Request(P2P_REST_URL, headers={"User-Agent": "Altare-EEW-Monitor/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _run_eew_loop() -> None:
    global _eew_running, _eew_mode
    try:
        hist = list(reversed(_eew_fetch_history()))
        for idx, item in enumerate(hist):
            _eew_record_item(item, notify_scratch=(idx == len(hist) - 1))
    except Exception as exc:
        print(f"[eew] initial history error: {exc}", flush=True)

    try:
        import websocket  # type: ignore

        _eew_mode = "WebSocket"
        _eew_running = True
        print("[eew] starting WebSocket listener", flush=True)
        while True:
            ws = websocket.WebSocketApp(
                P2P_WS_URL,
                on_message=lambda _ws, msg: _eew_record_item(json.loads(msg)),
                on_error=lambda _ws, err: print(f"[eew] ws error: {err}", flush=True),
            )
            ws.run_forever()
            time.sleep(5)
    except ImportError:
        _eew_mode = "REST Polling"
        _eew_running = True
        print("[eew] starting REST polling listener", flush=True)
        while True:
            try:
                for item in reversed(_eew_fetch_history()):
                    _eew_record_item(item)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                print(f"[eew] poll error: {exc}", flush=True)
            time.sleep(EEW_POLL_INTERVAL_SEC)


def start_eew_background() -> None:
    global _eew_started
    if _eew_started:
        return
    _eew_started = True
    threading.Thread(target=_run_eew_loop, daemon=True).start()


# ==============================================================================
# 3. Scratch クラウド変数 × Open-Meteo 天気予報バックエンド
# ==============================================================================
_scratch_started = False
_scratch_running = False
_scratch_error = ""


def decode_two_digit_rule(raw_value: str | int | float) -> float:
    s = str(raw_value).strip().split(".")[0]
    if len(s) < 3 or not s.isdigit():
        raise ValueError(f"不正な座標コードです: {raw_value}")
    sign = -1.0 if s[0] == "2" else 1.0
    int_len = int(s[1])
    digits = s[2:]
    if int_len == 0:
        num_str = f"0.{digits}"
    elif int_len < len(digits):
        num_str = f"{digits[:int_len]}.{digits[int_len:]}"
    else:
        num_str = digits.ljust(int_len, "0")
    return sign * float(num_str)


def encode_two_digit_rule(value: float, decimals: int = 1) -> str:
    sign_digit = "2" if value < 0 else "1"
    formatted = f"{abs(value):.{decimals}f}"
    int_part, frac_part = formatted.split(".", 1) if "." in formatted else (formatted, "")
    int_len = min(9, len(int_part))
    return f"{sign_digit}{int_len}{int_part}{frac_part}"


def map_open_meteo_code(wmo_code: int) -> int:
    if wmo_code in (0, 1):
        return 1
    if wmo_code in (2, 3):
        return 2
    if wmo_code in (45, 48):
        return 3
    if wmo_code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return 4
    if wmo_code in (71, 73, 75, 77, 85, 86):
        return 5
    if wmo_code in (95, 96, 99):
        return 6
    return 2


OPEN_METEO_DAILY = (
    "weather_code,temperature_2m_max,temperature_2m_min,sunrise,daylight_duration,sunset,"
    "sunshine_duration,moonrise,moonset,moon_phase,uv_index_max,apparent_temperature_min,"
    "apparent_temperature_max,wind_speed_10m_max,wind_gusts_10m_max,precipitation_probability_max,"
    "precipitation_hours,precipitation_sum,snowfall_sum,rain_sum"
)
OPEN_METEO_HOURLY = (
    "temperature_2m,pressure_msl,weather_code,precipitation_probability,precipitation,"
    "apparent_temperature,dew_point_2m,wind_speed_10m,wind_direction_10m,wind_gusts_10m,"
    "snowfall,rain,snow_depth,cloud_cover"
)
OPEN_METEO_CURRENT = (
    "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,wind_speed_10m,"
    "wind_direction_10m,wind_gusts_10m,precipitation,rain,snowfall,weather_code,"
    "cloud_cover,pressure_msl"
)


def fetch_open_meteo_raw(lat: float, lon: float) -> dict:
    url = (
        "https://api.open-meteo.com/v1/forecast?"
        + urllib.parse.urlencode({
            "latitude": f"{lat:.6f}",
            "longitude": f"{lon:.6f}",
            "daily": OPEN_METEO_DAILY,
            "hourly": OPEN_METEO_HOURLY,
            "current": OPEN_METEO_CURRENT,
            "timezone": "auto",
            "forecast_days": "15",
            "wind_speed_unit": "ms",
        })
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Scratch-Weather-Backend/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_open_meteo(lat: float, lon: float) -> tuple[int, float]:
    data = fetch_open_meteo_raw(lat, lon)
    cur = data.get("current") or data.get("current_weather") or {}
    wcode = cur.get("weather_code", cur.get("weathercode", 0))
    temp = cur.get("temperature_2m", cur.get("temperature", 0.0))
    return int(wcode), float(temp)


def _enc_s10_4(val) -> str:
    if val is None:
        return "0000"
    v = float(val)
    sign = "2" if v < 0 else "1"
    mag = min(999, max(0, int(round(abs(v) * 10))))
    return f"{sign}{mag:03d}"


def _enc_u10_3(val) -> str:
    if val is None:
        return "000"
    return f"{min(999, max(0, int(round(float(val) * 10)))):03d}"


def _enc_u10_4(val) -> str:
    if val is None:
        return "0000"
    return f"{min(9999, max(0, int(round(float(val) * 10)))):04d}"


def _enc_int(val, width: int) -> str:
    if val is None:
        return "0" * width
    cap = (10 ** width) - 1
    return f"{min(cap, max(0, int(round(float(val))))):0{width}d}"


def _enc_hhmm(iso_str) -> str:
    if not iso_str or not isinstance(iso_str, str) or "T" not in iso_str:
        return "9999"
    part = iso_str.split("T", 1)[1]
    digits = re.sub(r"\D", "", part)
    return (digits + "9999")[:4]


def encode_weather_now(data: dict) -> str:
    cur = data.get("current") or {}
    return "".join([
        "1",
        _enc_s10_4(cur.get("temperature_2m")),
        _enc_int(cur.get("relative_humidity_2m"), 3),
        _enc_s10_4(cur.get("apparent_temperature")),
        _enc_int(cur.get("is_day"), 1),
        _enc_u10_3(cur.get("wind_speed_10m")),
        _enc_int(cur.get("wind_direction_10m"), 3),
        _enc_u10_3(cur.get("wind_gusts_10m")),
        _enc_u10_4(cur.get("precipitation")),
        _enc_u10_4(cur.get("rain")),
        _enc_u10_4(cur.get("snowfall")),
        _enc_int(cur.get("weather_code"), 2),
        _enc_int(cur.get("cloud_cover"), 3),
        _enc_int(cur.get("pressure_msl"), 4),
    ])


def encode_weather_daily_chunks(data: dict) -> list[str]:
    daily = data.get("daily") or {}
    def _d(key: str, idx: int):
        arr = daily.get(key)
        if isinstance(arr, list) and idx < len(arr):
            return arr[idx]
        return None

    days: list[str] = []
    for i in range(15):
        days.append("".join([
            _enc_int(_d("weather_code", i), 2),
            _enc_s10_4(_d("temperature_2m_max", i)),
            _enc_s10_4(_d("temperature_2m_min", i)),
            _enc_hhmm(_d("sunrise", i)),
            _enc_int(_d("daylight_duration", i), 5),
            _enc_hhmm(_d("sunset", i)),
            _enc_int(_d("sunshine_duration", i), 5),
            _enc_hhmm(_d("moonrise", i)),
            _enc_hhmm(_d("moonset", i)),
            _enc_int((float(_d("moon_phase", i)) * 100) if _d("moon_phase", i) is not None else None, 3),
            _enc_u10_3(_d("uv_index_max", i)),
            _enc_s10_4(_d("apparent_temperature_min", i)),
            _enc_s10_4(_d("apparent_temperature_max", i)),
            _enc_u10_3(_d("wind_speed_10m_max", i)),
            _enc_u10_3(_d("wind_gusts_10m_max", i)),
            _enc_int(_d("precipitation_probability_max", i), 3),
            _enc_int(_d("precipitation_hours", i), 2),
            _enc_u10_4(_d("precipitation_sum", i)),
            _enc_u10_4(_d("snowfall_sum", i)),
            _enc_u10_4(_d("rain_sum", i)),
        ]))
    chunks = []
    for start in range(0, 15, 3):
        chunks.append("1" + "".join(days[start:start + 3]))
    return chunks


def encode_weather_daily_all(data: dict) -> str:
    """15日分の日別予報を1変数に統合する(1 + 15×73 = 1,096桁)。"""
    chunks = encode_weather_daily_chunks(data)
    return "1" + "".join(c[1:] for c in chunks)




def _enc_yyyymmddhhmm(iso_str) -> str:
    if not iso_str or not isinstance(iso_str, str):
        return "0" * 12
    digits = re.sub(r"\D", "", iso_str)
    return (digits + "0" * 12)[:12]


def _enc_signed_int(val, width: int) -> str:
    """符号1桁(1=正/0, 2=負) + 絶対値(width桁)"""
    if val is None:
        return "0" * (width + 1)
    v = int(round(float(val)))
    sign = "2" if v < 0 else "1"
    cap = (10 ** width) - 1
    return f"{sign}{min(cap, abs(v)):0{width}d}"


def _find_current_hour_index(data: dict) -> int:
    hourly_times = (data.get("hourly") or {}).get("time") or []
    cur_time = str((data.get("current") or {}).get("time") or "")
    if not hourly_times or not cur_time:
        return 0
    prefix = cur_time[:13]  # YYYY-MM-DDTHH
    for idx, t in enumerate(hourly_times):
        if str(t)[:13] == prefix:
            return idx
    return 0


def encode_weather_now_ext(data: dict) -> str:
    """現在時刻・UTCオフセット・標高・現在時間の露点/積雪深/降水確率(計37桁)"""
    cur = data.get("current") or {}
    hourly = data.get("hourly") or {}
    h_idx = _find_current_hour_index(data)

    def _h(key: str):
        arr = hourly.get(key)
        if isinstance(arr, list) and h_idx < len(arr):
            return arr[h_idx]
        return None

    offset_sec = data.get("utc_offset_seconds")
    offset_min = (int(offset_sec) // 60) if offset_sec is not None else None
    elev = data.get("elevation")
    snow_m = _h("snow_depth")
    snow_cm = (float(snow_m) * 100.0) if snow_m is not None else None

    return "".join([
        "1",
        _enc_yyyymmddhhmm(cur.get("time")),
        _enc_signed_int(offset_min, 4),
        _enc_signed_int(elev, 4),
        _enc_int(h_idx, 3),
        _enc_s10_4(_h("dew_point_2m")),
        _enc_int(snow_cm, 4),
        _enc_int(_h("precipitation_probability"), 3),
    ])


def encode_weather_hourly(data: dict, max_len: int = 100000) -> str:
    """OPEN_METEO_HOURLY の全14項目×最大360時間(15日分)を1変数にエンコードする。

    フォーマット:
      - ヘッダ16桁: "1" + 開始時刻YYYYMMDDHHmm(12) + 時間数(3)
      - 各時間49桁:
          temperature_2m(4) + pressure_msl(4) + weather_code(2)
          + precipitation_probability(3) + precipitation(4)
          + apparent_temperature(4) + dew_point_2m(4)
          + wind_speed_10m(3) + wind_direction_10m(3) + wind_gusts_10m(3)
          + snowfall(4) + rain(4) + snow_depth_cm(4) + cloud_cover(3)
    """
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    if not isinstance(times, list):
        times = []

    def _h(key: str, idx: int):
        arr = hourly.get(key)
        if isinstance(arr, list) and idx < len(arr):
            return arr[idx]
        return None

    max_hours_by_len = max(0, (max_len - 16) // 49)
    count = min(len(times), 360, max_hours_by_len)
    start_time = times[0] if times else ""
    parts = [f"1{_enc_yyyymmddhhmm(start_time)}{count:03d}"]
    for i in range(count):
        snow_m = _h("snow_depth", i)
        snow_cm = (float(snow_m) * 100.0) if snow_m is not None else None
        parts.append("".join([
            _enc_s10_4(_h("temperature_2m", i)),
            _enc_int(_h("pressure_msl", i), 4),
            _enc_int(_h("weather_code", i), 2),
            _enc_int(_h("precipitation_probability", i), 3),
            _enc_u10_4(_h("precipitation", i)),
            _enc_s10_4(_h("apparent_temperature", i)),
            _enc_s10_4(_h("dew_point_2m", i)),
            _enc_u10_3(_h("wind_speed_10m", i)),
            _enc_int(_h("wind_direction_10m", i), 3),
            _enc_u10_3(_h("wind_gusts_10m", i)),
            _enc_u10_4(_h("snowfall", i)),
            _enc_u10_4(_h("rain", i)),
            _enc_int(snow_cm, 4),
            _enc_int(_h("cloud_cover", i), 3),
        ]))
    return "".join(parts)[:max_len]


# ==============================================================================
# 3.5. 気象庁 防災気象情報 (r8 JSON) 警報・注意報取得 & TurboWarpエンコード
# ==============================================================================
GSI_REVERSE_GEOCODE_URL = "https://mreversegeocoder.gsi.go.jp/reverse-geocoder/LonLatToAddress"
JMA_AREA_JSON_URL = "https://www.jma.go.jp/bosai/common/const/area.json"
JMA_WARNING_R8_URL = "https://www.jma.go.jp/bosai/warning/data/r8/{office_code}.json"

JMA_WARNING_LEVEL_MAP: dict[str, int] = {
    # 特別警報 (レベル5相当)
    "32": 5, "33": 5, "35": 5, "36": 5, "37": 5, "38": 5, "39": 5,
    # 危険警報 (レベル4相当)
    "43": 4, "48": 4, "49": 4,
    # 警報 (レベル3相当)
    "02": 3, "03": 3, "05": 3, "06": 3, "07": 3, "08": 3, "09": 3,
    # 注意報 (レベル2)
    "10": 2, "12": 2, "13": 2, "14": 2, "15": 2, "16": 2, "17": 2,
    "19": 2, "20": 2, "21": 2, "22": 2, "23": 2, "24": 2, "25": 2,
    "26": 2, "29": 2,
}

JMA_WARNING_NAME_MAP: dict[str, str] = {
    "32": "暴風雪特別警報", "33": "大雨特別警報", "35": "暴風特別警報",
    "36": "大雪特別警報", "37": "波浪特別警報", "38": "高潮特別警報",
    "39": "土砂災害特別警報",
    "43": "大雨危険警報", "48": "高潮危険警報", "49": "土砂災害危険警報",
    "02": "暴風雪警報", "03": "大雨警報", "05": "暴風警報",
    "06": "大雪警報", "07": "波浪警報", "08": "高潮警報",
    "09": "土砂災害警報",
    "10": "大雨注意報", "12": "大雪注意報", "13": "風雪注意報",
    "14": "雷注意報", "15": "強風注意報", "16": "波浪注意報",
    "17": "融雪注意報", "19": "高潮注意報", "20": "濃霧注意報",
    "21": "乾燥注意報", "22": "なだれ注意報", "23": "低温注意報",
    "24": "霜注意報", "25": "着氷注意報", "26": "着雪注意報",
    "29": "土砂災害注意報",
}

_jma_cache_lock = threading.Lock()
_jma_area_cache: dict = {"ts": 0.0, "data": None}
_jma_office_cache: dict[str, tuple[float, list]] = {}
_gsi_geocode_cache: dict[tuple[float, float], tuple[float, str]] = {}


def _is_in_japan_bbox(lat: float, lon: float) -> bool:
    return 20.0 <= lat <= 46.5 and 122.0 <= lon <= 155.0


def _reverse_geocode_japan_muni(lat: float, lon: float) -> str:
    """国土地理院逆ジオコーダで日本領土内か判定し、5桁市区町村コードを返す（国外/海上は空文字）。"""
    if not _is_in_japan_bbox(lat, lon):
        return ""
    key = (round(lat, 4), round(lon, 4))
    now = time.time()
    with _jma_cache_lock:
        cached = _gsi_geocode_cache.get(key)
        if cached and (now - cached[0]) < 86400:
            return cached[1]
    resp = requests.get(
        GSI_REVERSE_GEOCODE_URL,
        params={"lat": f"{lat:.6f}", "lon": f"{lon:.6f}"},
        timeout=6,
    )
    resp.raise_for_status()
    data = resp.json() if resp.content else {}
    results = data.get("results") if isinstance(data, dict) else None
    muni_cd = ""
    if isinstance(results, dict) and results.get("muniCd"):
        muni_cd = str(results["muniCd"]).strip().zfill(5)
    with _jma_cache_lock:
        if len(_gsi_geocode_cache) > 512:
            _gsi_geocode_cache.clear()
        _gsi_geocode_cache[key] = (now, muni_cd)
    return muni_cd


def _get_jma_area_table() -> dict:
    now = time.time()
    with _jma_cache_lock:
        if _jma_area_cache["data"] is not None and (now - _jma_area_cache["ts"]) < 86400:
            return _jma_area_cache["data"]
    resp = requests.get(JMA_AREA_JSON_URL, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    with _jma_cache_lock:
        _jma_area_cache["ts"] = now
        _jma_area_cache["data"] = data
    return data


def _resolve_jma_area_hierarchy(class20_code: str, area_data: dict) -> tuple[str, str, str]:
    """class20コード(7桁)から (office_code, class10_code, area_name) を解決する。"""
    offices = area_data.get("offices") or {}
    class10s = area_data.get("class10s") or {}
    class15s = area_data.get("class15s") or {}
    class20s = area_data.get("class20s") or {}

    info20 = class20s.get(class20_code)
    if not isinstance(info20, dict):
        return "", "", ""
    area_name = str(info20.get("name") or "")
    p15 = str(info20.get("parent") or "")
    info15 = class15s.get(p15) or {}
    p10 = str(info15.get("parent") or p15)
    if p10 not in class10s and p15 in class10s:
        p10 = p15
    info10 = class10s.get(p10) or {}
    office_code = str(info10.get("parent") or "")
    if office_code not in offices:
        office_code = ""
    return office_code, (p10 if p10 in class10s else ""), area_name


def _get_jma_warning_reports(office_code: str) -> list:
    now = time.time()
    with _jma_cache_lock:
        cached = _jma_office_cache.get(office_code)
        if cached and (now - cached[0]) < 120:
            return cached[1]
    url = JMA_WARNING_R8_URL.format(office_code=office_code)
    resp = requests.get(url, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    reports = data if isinstance(data, list) else []
    with _jma_cache_lock:
        _jma_office_cache[office_code] = (now, reports)
    return reports


def _format_jma_mmddhhmm(iso_str) -> str:
    if not iso_str or not isinstance(iso_str, str):
        return "00000000"
    m = re.match(r"^\d{4}-(\d{2})-(\d{2})T(\d{2}):(\d{2})", iso_str.strip())
    if not m:
        return "00000000"
    return "".join(m.groups())


def _extract_active_jma_warnings(reports: list, class20_code: str, class10_code: str = "") -> list[dict]:
    """r8形式の報配列から対象地域の発表中（発表・継続）の警報・注意報を抽出する。"""
    def _collect(key_name: str, target_code: str) -> list[dict]:
        found: dict[str, dict] = {}
        for rep in reports:
            if not isinstance(rep, dict):
                continue
            warning_obj = rep.get("warning") or {}
            items = warning_obj.get(key_name) or []
            if not isinstance(items, list):
                continue
            rep_dt = str(rep.get("reportDatetime") or "")
            data_type = str(rep.get("dataTypeCode") or "")
            for item in items:
                if not isinstance(item, dict) or str(item.get("areaCode") or "") != target_code:
                    continue
                for kind in (item.get("kinds") or []):
                    if not isinstance(kind, dict):
                        continue
                    status = str(kind.get("status") or "").strip()
                    if status not in ("発表", "継続"):
                        continue
                    code = str(kind.get("code") or "").strip().zfill(2)
                    if not code.isdigit():
                        continue
                    status_digit = "1" if status == "発表" else "2"
                    prev = found.get(code)
                    if prev is None or (status_digit == "1" and prev["status_digit"] != "1"):
                        level = JMA_WARNING_LEVEL_MAP.get(code, 0)
                        found[code] = {
                            "code": code,
                            "name": JMA_WARNING_NAME_MAP.get(code, f"コード{code}"),
                            "status": status,
                            "status_digit": status_digit,
                            "level": level,
                            "report_datetime": rep_dt,
                            "report_mmddhhmm": _format_jma_mmddhhmm(rep_dt),
                            "data_type": data_type,
                        }
        return sorted(found.values(), key=lambda x: (-x["level"], x["code"]))

    res = _collect("class20Items", class20_code) if class20_code else []
    if not res and class10_code:
        res = _collect("class10Items", class10_code)
    return res


def fetch_jma_warnings_for_latlon(lat: float, lon: float) -> dict:
    """緯度経度から日本領土内かを判定し、該当地域の気象庁r8警報・注意報を取得する。"""
    muni_cd = _reverse_geocode_japan_muni(lat, lon)
    if not muni_cd:
        return {"in_japan": False, "class20_code": "", "office_code": "", "area_name": "", "warnings": []}
    class20_code = f"{muni_cd}00"
    try:
        area_data = _get_jma_area_table()
        office_code, class10_code, area_name = _resolve_jma_area_hierarchy(class20_code, area_data)
        if not office_code:
            return {
                "in_japan": True,
                "class20_code": class20_code,
                "office_code": "",
                "area_name": area_name,
                "warnings": [],
                "error": "office_code_not_found",
            }
        reports = _get_jma_warning_reports(office_code)
        warnings = _extract_active_jma_warnings(reports, class20_code, class10_code)
        return {
            "in_japan": True,
            "class20_code": class20_code,
            "office_code": office_code,
            "area_name": area_name,
            "warnings": warnings,
        }
    except Exception as exc:
        return {
            "in_japan": True,
            "class20_code": class20_code,
            "office_code": "",
            "area_name": "",
            "warnings": [],
            "error": str(exc),
        }


def encode_jma_warnings(info: dict, max_len: int = 100000) -> str:
    """気象庁警報・注意報をTurboWarpクラウド変数向けの純粋な数字列にエンコードする。

    フォーマット:
      - 日本国外/海上: "0"
      - 日本国内(取得エラー): "9" + class20(7桁)
      - 日本国内(正常): "1" + class20(7桁) + office(6桁) + 件数(2桁)
        + 各件12桁[code(2) + status(1: 1=発表,2=継続) + level(1) + MMDDHHmm(8)]
    """
    if not info or not info.get("in_japan"):
        return "0"
    class20 = re.sub(r"\D", "", str(info.get("class20_code") or "")).zfill(7)[:7]
    if info.get("error"):
        return f"9{class20}"[:max_len]
    office = re.sub(r"\D", "", str(info.get("office_code") or "")).zfill(6)[:6]
    warnings = list(info.get("warnings") or [])
    if len(warnings) > 99:
        warnings = warnings[:99]
    parts = [f"1{class20}{office}{len(warnings):02d}"]
    for w in warnings:
        code = re.sub(r"\D", "", str(w.get("code") or "")).zfill(2)[:2]
        st = "1" if str(w.get("status_digit") or "") == "1" else "2"
        lv = str(max(0, min(9, int(w.get("level") or 0))))
        mmddhhmm = re.sub(r"\D", "", str(w.get("report_mmddhhmm") or "")).zfill(8)[:8]
        parts.append(f"{code}{st}{lv}{mmddhhmm}")
    return "".join(parts)[:max_len]


def _env_tw_or_scratch(suffix: str, default: str = "") -> str:
    """TURBOWARP_<suffix> と SCRATCH_<suffix> のどちらも受け付ける（TURBOWARP_ 優先）。"""
    return (
        os.environ.get(f"TURBOWARP_{suffix}", "").strip()
        or os.environ.get(f"SCRATCH_{suffix}", "").strip()
        or default
    )


TURBOWARP_CLOUD_WS = "wss://clouddata.turbowarp.org"
TURBOWARP_MAX_CLOUD_LEN = int(_env_tw_or_scratch("MAX_CLOUD_LEN", "100000"))


def _run_scratch_loop() -> None:
    """TurboWarp Cloud (wss://clouddata.turbowarp.org) に認証なしで接続し、天気・地震変数を同期する"""
    global _scratch_running, _scratch_error
    import websocket

    cloud_ws_url = _env_tw_or_scratch("CLOUD_WS", TURBOWARP_CLOUD_WS)
    project_id = _env_tw_or_scratch("PROJECT_ID")
    eq_project_id = _env_tw_or_scratch("EQ_PROJECT_ID") or project_id
    tw_username = _env_tw_or_scratch("USERNAME", "tw_backend")
    # TurboWarp ユーザー名は英数字と _ - のみ・長さ制限に収める
    tw_username = re.sub(r"[^A-Za-z0-9_-]", "", tw_username)[:20] or "tw_backend"

    lat_var = _env_tw_or_scratch("LAT_VAR", "lat").lstrip("☁ ")
    lon_var = _env_tw_or_scratch("LON_VAR", "lon").lstrip("☁ ")
    weather_var = _env_tw_or_scratch("WEATHER_VAR", "weather").lstrip("☁ ")
    temp_var = _env_tw_or_scratch("TEMP_VAR", "temp").lstrip("☁ ")
    weather_now_var = _env_tw_or_scratch("WEATHER_NOW_VAR", "weather_now").lstrip("☁ ")
    eq_var = _env_tw_or_scratch("EQ_VAR", "eq").lstrip("☁ ")
    alert_var = _env_tw_or_scratch("ALERT_VAR", "weather_alert").lstrip("☁ ")
    daily_all_var = _env_tw_or_scratch("DAILY_VAR", "daily_all").lstrip("☁ ")
    hourly_var = _env_tw_or_scratch("HOURLY_VAR", "weather_hourly").lstrip("☁ ")

    send_lock = threading.Lock()
    active_ws_ref: list = [None]
    active_eq_ws_ref: list = [None]

    def _tw_send_set(ws_obj, pid: str, var_name: str, value) -> None:
        if ws_obj is None or not pid:
            return
        name = var_name if var_name.startswith("☁ ") else f"☁ {var_name}"
        val_str = str(value)
        if len(val_str) > TURBOWARP_MAX_CLOUD_LEN:
            val_str = val_str[:TURBOWARP_MAX_CLOUD_LEN]
        payload = json.dumps({
            "method": "set",
            "user": tw_username,
            "project_id": str(pid),
            "name": name,
            "value": val_str,
        })
        with send_lock:
            ws_obj.send(payload)

    def _eq_sender_worker() -> None:
        while True:
            with _scratch_eq_cond:
                while not _scratch_eq_queue or active_eq_ws_ref[0] is None:
                    _scratch_eq_cond.wait(timeout=5.0)
                payload = _scratch_eq_queue.popleft()
                ws_obj = active_eq_ws_ref[0]
            if ws_obj is None:
                continue
            try:
                _tw_send_set(ws_obj, eq_project_id, eq_var, payload)
                print(f"[turbowarp_eq] set {eq_var}={payload}", flush=True)
            except Exception as exc:
                print(f"[turbowarp_eq] send error: {exc}", flush=True)
            time.sleep(0.25)

    threading.Thread(target=_eq_sender_worker, daemon=True).start()

    def _open_tw_ws(pid: str):
        ws = websocket.create_connection(cloud_ws_url, timeout=15)
        ws.send(json.dumps({
            "method": "handshake",
            "user": tw_username,
            "project_id": str(pid),
        }))
        return ws

    state: dict[str, float | None] = {"lat": None, "lon": None}
    state_lock = threading.Lock()

    while True:
        ws = None
        eq_ws = None
        try:
            main_pid = project_id or eq_project_id
            ws = _open_tw_ws(main_pid)
            active_ws_ref[0] = ws

            if eq_project_id and eq_project_id != main_pid:
                eq_ws = _open_tw_ws(eq_project_id)
                active_eq_ws_ref[0] = eq_ws
            else:
                active_eq_ws_ref[0] = ws

            with _scratch_eq_cond:
                _scratch_eq_cond.notify_all()

            _scratch_running = True
            _scratch_error = ""
            print(f"[turbowarp] connected to {cloud_ws_url} (project={main_pid}, eq_project={eq_project_id})", flush=True)

            ws.settimeout(30.0)
            while True:
                try:
                    raw_msg = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw_msg:
                    break
                for line in str(raw_msg).splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("method") != "set":
                        continue
                    if not is_weather_enabled():
                        continue
                    var_name = str(msg.get("name", "")).lstrip("☁ ").strip()
                    raw_val = msg.get("value", "")
                    if var_name not in (lat_var, lon_var):
                        continue
                    try:
                        coord = decode_two_digit_rule(raw_val)
                    except Exception as exc:
                        print(f"[turbowarp_weather] decode error ({var_name}={raw_val}): {exc}", flush=True)
                        continue

                    with state_lock:
                        if var_name == lat_var:
                            state["lat"] = coord
                        else:
                            state["lon"] = coord
                        lat_v, lon_v = state["lat"], state["lon"]

                    if lat_v is None or lon_v is None:
                        continue
                    if not (-90 <= lat_v <= 90 and -180 <= lon_v <= 180):
                        continue

                    try:
                        raw_data = fetch_open_meteo_raw(lat_v, lon_v)
                        cur = raw_data.get("current") or raw_data.get("current_weather") or {}
                        wmo = int(cur.get("weather_code", cur.get("weathercode", 0)))
                        temp_c = float(cur.get("temperature_2m", cur.get("temperature", 0.0)))
                        simple_code = map_open_meteo_code(wmo)
                        encoded_temp = encode_two_digit_rule(temp_c, decimals=1)
                        now_pack = encode_weather_now(raw_data) + encode_weather_now_ext(raw_data)
                        daily_all_pack = encode_weather_daily_all(raw_data)
                        _tw_send_set(ws, main_pid, weather_var, simple_code)
                        time.sleep(0.15)
                        _tw_send_set(ws, main_pid, temp_var, encoded_temp)
                        time.sleep(0.15)
                        _tw_send_set(ws, main_pid, weather_now_var, now_pack)
                        time.sleep(0.15)
                        _tw_send_set(ws, main_pid, daily_all_var, daily_all_pack)
                        hourly_pack = encode_weather_hourly(raw_data, max_len=TURBOWARP_MAX_CLOUD_LEN)
                        time.sleep(0.15)
                        _tw_send_set(ws, main_pid, hourly_var, hourly_pack)
                        try:
                            jma_info = fetch_jma_warnings_for_latlon(lat_v, lon_v)
                            alert_pack = encode_jma_warnings(jma_info, max_len=TURBOWARP_MAX_CLOUD_LEN)
                            time.sleep(0.15)
                            _tw_send_set(ws, main_pid, alert_var, alert_pack)
                            if jma_info.get("in_japan"):
                                w_names = ", ".join(f"{w['name']}({w['status']})" for w in jma_info.get("warnings") or []) or "なし"
                                print(f"[turbowarp_alert] {jma_info.get('area_name') or jma_info.get('class20_code')} -> {w_names}", flush=True)
                        except Exception as jma_exc:
                            print(f"[turbowarp_alert] jma warning error: {jma_exc}", flush=True)
                    except Exception as exc:
                        print(f"[turbowarp_weather] weather/send error: {exc}", flush=True)
        except Exception as exc:
            _scratch_running = False
            _scratch_error = str(exc)
            print(f"[turbowarp] error: {exc} (retrying in 10s)", flush=True)
        finally:
            active_ws_ref[0] = None
            active_eq_ws_ref[0] = None
            for w in (ws, eq_ws):
                if w is not None:
                    try:
                        w.close()
                    except Exception:
                        pass
        time.sleep(10)

def start_scratch_weather_background() -> None:
    global _scratch_started
    if _scratch_started or not (
        os.environ.get("TURBOWARP_PROJECT_ID", "").strip()
        or os.environ.get("TURBOWARP_EQ_PROJECT_ID", "").strip()
        or os.environ.get("SCRATCH_PROJECT_ID", "").strip()
        or os.environ.get("SCRATCH_EQ_PROJECT_ID", "").strip()
    ):
        return
    _scratch_started = True
    threading.Thread(target=_run_scratch_loop, daemon=True).start()


start_eew_background()
start_scratch_weather_background()


# ==============================================================================
# 4. 動画ダウンローダー (yt-dlp + storage.to)
# ==============================================================================
executor = ThreadPoolExecutor(max_workers=1)
jobs_lock = threading.Lock()
rate_lock = threading.Lock()
process_lock = threading.Lock()
is_busy = False

DEFAULT_VISITOR_TOKEN = uuid.uuid4().hex


@app.before_request
def handle_preflight():
    if request.method == "OPTIONS":
        resp = make_response("", 204)
        resp.headers["Access-Control-Allow-Origin"] = ALLOWED_ORIGIN
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Max-Age"] = "86400"
        return resp
    return None


@app.errorhandler(Exception)
def handle_unexpected_error(exc):
    if request.path.startswith("/api/"):
        return jsonify({"error": f"サーバーエラー: {exc}"}), 500
    return make_response(f"Internal Server Error: {exc}", 500)


@app.after_request
def add_cors_headers(resp):
    resp.headers["Access-Control-Allow-Origin"] = ALLOWED_ORIGIN
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return resp


class DownloadCancelled(Exception):
    """ユーザーによるキャンセル時に送出する例外"""


@dataclass
class DownloadJob:
    job_id: str
    status: str = "queued"
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    filename: str = ""
    share_url: str = ""
    expires_at: str = ""
    human_size: str = ""
    error: str = ""
    cancelled: bool = False
    created_at: float = field(default_factory=time.time)


JOBS: dict[str, DownloadJob] = {}
RATE_BUCKETS: dict[str, list[float]] = {}


class ProgressFileReader:
    def __init__(self, file_obj, total_size: int, callback: Callable[[int], None]):
        self._f = file_obj
        self._total = total_size
        self._callback = callback

    def __len__(self) -> int:
        return self._total

    def read(self, size: int = -1) -> bytes:
        chunk = self._f.read(size)
        if chunk:
            self._callback(len(chunk))
        return chunk


class ProgressBytesReader:
    def __init__(self, data: bytes, callback: Callable[[int], None]):
        self._data = data
        self._pos = 0
        self._callback = callback

    def __len__(self) -> int:
        return len(self._data)

    def read(self, size: int = -1) -> bytes:
        if self._pos >= len(self._data):
            return b""
        if size is None or size < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
        else:
            chunk = self._data[self._pos:self._pos + size]
            self._pos += len(chunk)
        if chunk:
            self._callback(len(chunk))
        return chunk


class ProgressFileSliceReader:
    def __init__(self, file_obj, offset: int, length: int, callback: Callable[[int], None]):
        self._f = file_obj
        self._f.seek(offset)
        self._remaining = length
        self._length = length
        self._callback = callback

    def __len__(self) -> int:
        return self._length

    def read(self, size: int = -1) -> bytes:
        if self._remaining <= 0:
            return b""
        to_read = self._remaining if (size is None or size < 0) else min(size, self._remaining)
        chunk = self._f.read(to_read)
        if chunk:
            self._remaining -= len(chunk)
            self._callback(len(chunk))
        return chunk


def get_client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def check_rate_limit(ip: str) -> bool:
    now = time.time()
    with rate_lock:
        timestamps = [t for t in RATE_BUCKETS.get(ip, []) if now - t < 60]
        if len(timestamps) >= RATE_LIMIT_PER_MIN:
            RATE_BUCKETS[ip] = timestamps
            return False
        timestamps.append(now)
        RATE_BUCKETS[ip] = timestamps
        return True


def is_safe_public_url(url: str) -> tuple[bool, str]:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False, "URLの形式が不正です。"

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False, "有効な http/https のURLを入力してください。"

    try:
        addr_infos = socket.getaddrinfo(parsed.hostname, None)
    except socket.gaierror:
        return False, "ホスト名を解決できませんでした。"

    for info in addr_infos:
        ip_str = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            return False, "IPアドレスの検証に失敗しました。"
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
        ):
            return False, "ローカルまたはプライベートネットワークへのアクセスは禁止されています。"

    return True, ""


def apply_proxy_if_needed(ydl_opts: dict, url: str, vpn_id: str = "") -> None:
    if vpn_id == "none":
        return
    if vpn_id and vpn_id in VPN_PROFILES:
        switch_wireproxy(vpn_id)
    proxy_url = YTDLP_PROXY
    if not proxy_url:
        return
    if YTDLP_PROXY_DOMAINS == "*":
        ydl_opts["proxy"] = proxy_url
        return

    host = (urlparse(url).hostname or "").lower()
    domains = [d.strip().lower() for d in YTDLP_PROXY_DOMAINS.split(",") if d.strip()]
    if any(host == d or host.endswith(f".{d}") for d in domains):
        ydl_opts["proxy"] = proxy_url


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "video"


def storage_to_headers(owner_token: str = "") -> dict[str, str]:
    headers = {"X-Visitor-Token": DEFAULT_VISITOR_TOKEN}
    if STORAGE_TO_API_TOKEN:
        headers["Authorization"] = f"Bearer {STORAGE_TO_API_TOKEN}"
    elif owner_token:
        headers["Authorization"] = f"Owner {owner_token}"
    if owner_token:
        headers["X-Owner-Token"] = owner_token
    return headers


def safe_json(resp: requests.Response) -> dict:
    try:
        return resp.json()
    except ValueError:
        raise RuntimeError(f"storage.to HTTP {resp.status_code}: {resp.text[:200]}")


def upload_to_storage_to(
    job_id: str,
    file_path: Path,
    filename: str,
    expiry_days: int = 7,
    use_vpn: bool = False,
    proxy_url: str = "",
) -> dict:
    file_size = file_path.stat().st_size
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    tag = job_id[:8]
    effective_proxy = (proxy_url or "").strip() or (YTDLP_PROXY if use_vpn else "")
    proxies = {"http": effective_proxy, "https": effective_proxy} if (use_vpn and effective_proxy) else None
    print(f"[{tag}] storage.to init: {filename} ({file_size} bytes, vpn={bool(proxies)})", flush=True)

    init_resp = requests.post(
        f"{STORAGE_TO_BASE}/upload/init",
        headers=storage_to_headers(),
        json={"filename": filename[:255], "content_type": content_type, "size": file_size},
        proxies=proxies,
        timeout=(15, 30),
    )
    init_data = safe_json(init_resp)
    if not init_resp.ok or not init_data.get("success"):
        raise RuntimeError(init_data.get("error", f"storage.to init failed ({init_resp.status_code})"))

    r2_key = init_data["r2_key"]
    owner_token = init_data.get("owner_token", "")
    upload_type = init_data.get("type", "single")

    uploaded_bytes = 0
    start_time = time.time()
    last_ui_update = 0.0
    progress_lock = threading.Lock()

    def on_bytes_sent(n: int) -> None:
        nonlocal uploaded_bytes, last_ui_update
        now = time.time()
        with progress_lock:
            uploaded_bytes += n
            cur_bytes = uploaded_bytes
            if (now - last_ui_update) < 0.25 and cur_bytes < file_size:
                return
            last_ui_update = now
        elapsed = max(0.1, now - start_time)
        mb_per_s = (cur_bytes / (1024 * 1024)) / elapsed
        pct = round((cur_bytes / max(1, file_size)) * 100, 1)
        with jobs_lock:
            j = JOBS.get(job_id)
            if j:
                if j.cancelled:
                    raise DownloadCancelled("ユーザーによりキャンセルされました。")
                j.progress = min(99.5, pct)
                j.speed = f"{mb_per_s:.2f} MB/s"

    if upload_type == "single":
        upload_url = init_data["upload_url"]
        with file_path.open("rb") as f:
            reader = ProgressFileReader(f, file_size, on_bytes_sent)
            put_resp = requests.put(
                upload_url,
                data=reader,
                headers={"Content-Type": content_type},
                proxies=proxies,
                timeout=(15, 180),
            )
        if not put_resp.ok:
            raise RuntimeError(f"storage.to single PUT failed ({put_resp.status_code}): {put_resp.text[:200]}")

    elif upload_type == "multipart":
        upload_id = init_data["upload_id"]
        part_size = int(init_data["part_size"])
        total_parts = int(init_data["total_parts"])
        part_urls: dict[int, str] = {
            int(k): v for k, v in (init_data.get("initial_urls") or {}).items()
        }

        missing_parts = [p for p in range(1, total_parts + 1) if p not in part_urls]
        if missing_parts:
            parts_resp = requests.post(
                f"{STORAGE_TO_BASE}/upload/parts",
                headers=storage_to_headers(owner_token),
                json={"upload_id": upload_id, "part_numbers": missing_parts},
                proxies=proxies,
                timeout=(15, 30),
            )
            parts_data = safe_json(parts_resp)
            if not parts_resp.ok or not parts_data.get("success"):
                raise RuntimeError(parts_data.get("error", "storage.to /upload/parts failed"))
            for item in parts_data.get("part_urls", []):
                part_urls[int(item["partNumber"])] = item["url"]

        workers = max(1, min(16, int(os.environ.get("UPLOAD_CONCURRENCY", "8")), total_parts))
        print(f"[{tag}] storage.to multipart: {total_parts} parts ({part_size} bytes/part, workers={workers})", flush=True)
        gc.collect()
        tls_local = threading.local()

        def _upload_one_part(part_num: int) -> dict:
            sess = getattr(tls_local, "session", None)
            if sess is None:
                sess = requests.Session()
                tls_local.session = sess
            offset = (part_num - 1) * part_size
            part_len = min(part_size, max(0, file_size - offset))
            max_tries = 4
            for attempt in range(1, max_tries + 1):
                attempt_sent = 0

                def _part_cb(n: int) -> None:
                    nonlocal attempt_sent
                    attempt_sent += n
                    on_bytes_sent(n)

                try:
                    with file_path.open("rb") as pf:
                        reader = ProgressFileSliceReader(pf, offset, part_len, _part_cb)
                        put_resp = sess.put(
                            part_urls[part_num],
                            data=reader,
                            headers={"Content-Length": str(part_len)},
                            proxies=proxies,
                            timeout=(15, 180),
                        )
                    if put_resp.ok:
                        print(f"[{tag}] storage.to part {part_num}/{total_parts} done", flush=True)
                        return {"partNumber": part_num, "etag": put_resp.headers.get("ETag", "")}
                    if put_resp.status_code in (429, 500, 502, 503, 504) and attempt < max_tries:
                        print(f"[{tag}] storage.to part {part_num} HTTP {put_resp.status_code}, retry {attempt}/{max_tries - 1}", flush=True)
                        on_bytes_sent(-attempt_sent)
                        time.sleep(1.5 * attempt)
                        continue
                    raise RuntimeError(f"Part {part_num} PUT failed ({put_resp.status_code})")
                except requests.exceptions.RequestException as exc:
                    if attempt < max_tries:
                        print(f"[{tag}] storage.to part {part_num} error ({exc}), retry {attempt}/{max_tries - 1}", flush=True)
                        on_bytes_sent(-attempt_sent)
                        time.sleep(1.5 * attempt)
                        continue
                    raise RuntimeError(f"Part {part_num} PUT failed: {exc}")

        uploaded_parts: list[dict] = []
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                uploaded_parts = list(pool.map(_upload_one_part, range(1, total_parts + 1)))
            uploaded_parts.sort(key=lambda x: x["partNumber"])

            comp_resp = requests.post(
                f"{STORAGE_TO_BASE}/upload/complete-multipart",
                headers=storage_to_headers(owner_token),
                json={"upload_id": upload_id, "parts": uploaded_parts},
                proxies=proxies,
                timeout=(15, 60),
            )
            comp_data = safe_json(comp_resp)
            if not comp_resp.ok or not comp_data.get("success"):
                raise RuntimeError(comp_data.get("error", "complete-multipart failed"))
        except Exception:
            try:
                requests.post(
                    f"{STORAGE_TO_BASE}/upload/abort",
                    headers=storage_to_headers(owner_token),
                    json={"upload_id": upload_id},
                    proxies=proxies,
                    timeout=10,
                )
            except Exception:
                pass
            raise
    else:
        raise RuntimeError(f"未対応のアップロード方式です: {upload_type}")

    confirm_resp = requests.post(
        f"{STORAGE_TO_BASE}/upload/confirm",
        headers=storage_to_headers(owner_token),
        json={"filename": filename[:255], "size": file_size, "content_type": content_type, "r2_key": r2_key},
        proxies=proxies,
        timeout=(15, 30),
    )
    confirm_data = safe_json(confirm_resp)
    if not confirm_resp.ok or not confirm_data.get("success"):
        raise RuntimeError(confirm_data.get("error", "storage.to confirm failed"))

    file_info = confirm_data["file"]
    file_id = file_info["id"]
    confirm_owner_token = confirm_data.get("owner_token") or owner_token

    expiry_resp = requests.post(
        f"{STORAGE_TO_BASE}/file/{file_id}/expiry",
        headers=storage_to_headers(confirm_owner_token),
        json={"days": expiry_days},
        proxies=proxies,
        timeout=(15, 30),
    )
    print(
        f"[{tag}] storage.to expiry={expiry_days} status={expiry_resp.status_code} body={expiry_resp.text[:250]}",
        flush=True,
    )
    if expiry_resp.ok:
        exp_data = safe_json(expiry_resp)
        new_expires = (exp_data.get("file") or {}).get("expires_at") or exp_data.get("expires_at")
        if new_expires:
            file_info["expires_at"] = new_expires

    if STORAGE_MAX_DOWNLOADS > 0:
        md_resp = requests.post(
            f"{STORAGE_TO_BASE}/file/{file_id}/max-downloads",
            headers=storage_to_headers(confirm_owner_token),
            json={"max_downloads": STORAGE_MAX_DOWNLOADS},
            proxies=proxies,
            timeout=(15, 30),
        )
        print(
            f"[{tag}] storage.to max-downloads={STORAGE_MAX_DOWNLOADS} status={md_resp.status_code} body={md_resp.text[:200]}",
            flush=True,
        )
        if not md_resp.ok:
            raise RuntimeError(f"max-downloads 設定失敗 ({md_resp.status_code}): {md_resp.text[:200]}")

    return file_info


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\[[0-9]{1,2}(?:;[0-9]{1,3})*m")


def _strip_ansi(text) -> str:
    return _ANSI_RE.sub("", str(text or "")).strip()


def _summarize_user_error(exc, prefix: str = "処理に失敗しました") -> str:
    """生の例外・ANSIコード・長文エラーを隠し、利用者向けの簡潔な日本語に要約する。"""
    raw = _strip_ansi(exc)
    low = raw.lower()

    if any(k in raw for k in ("終了時刻", "時刻形式", "区間切り抜き", "ダウンロード後のファイルが見つかりません", "不正なフォーマット")):
        return raw[:120]
    if any(k in low for k in ("not a bot", "sign in to confirm", "use --cookies")):
        return "YouTube 側のボット確認でブロックされました。VPN 地域を変えるか、少し時間をおいてお試しください。"
    if any(k in low for k in ("not available in your country", "geo-restricted", "not made this video available")):
        return "現在の接続地域からは取得できない動画です。別の VPN 地域に切り替えてお試しください。"
    if any(k in raw for k in ("配信終了", "配信期間", "期限切れ", "公開終了", "公開期間", "対象が存在しません")) or any(
        k in low
        for k in (
            "expired",
            "no longer available",
            "not currently available",
            "has ended",
            "end of distribution",
            "distribution has ended",
            "broadcast has ended",
            "http error 410",
            "410 gone",
        )
    ):
        return "配信期間が終了しているため取得できません。"
    if any(k in low for k in ("private video", "video unavailable", "has been removed", "this video is unavailable", "404")):
        return "動画が非公開・削除済み、または取得できない状態です。"
    if any(k in low for k in ("drm", "encrypted", "copyright")):
        return "保護された動画（DRM・権利制限など）のため取得できません。"
    if "unsupported url" in low:
        return "対応していない URL です。"
    if any(k in low for k in ("larger than max-filesize", "max_filesize", "file is larger")):
        return f"ファイルサイズが上限（{MAX_FILESIZE_MB}MB）を超えています。低画質や区間切り抜きをお試しください。"
    if any(k in low for k in ("postprocessing", "ffmpeg", "stream #")):
        return "動画の結合・変換処理に失敗しました。別の画質または形式（MP4など）をお試しください。"
    if any(k in low for k in ("storage.to", "put failed", "part ")):
        return "アップロード先への送信に失敗しました。少し待ってから再試行してください。"
    if any(k in low for k in ("429", "too many requests")):
        return "リクエスト制限がかかりました。しばらく待ってから再試行してください。"
    if any(k in low for k in ("timed out", "timeout", "connection refused", "newconnectionerror", "socks", "proxy", "name or service not known")):
        return "通信がタイムアウトまたは失敗しました。接続地域（VPN）を変更するか再試行してください。"
    return f"{prefix}。時間をおいて再試行するか、別の形式・接続地域をお試しください。"


def _parse_time_seconds(val) -> float | None:
    """空文字は None、SS / MM:SS / HH:MM:SS を秒数(float)に変換する。不正値は ValueError。"""
    s = str(val or "").strip()
    if not s:
        return None
    parts = s.split(":")
    if len(parts) > 3:
        raise ValueError(f"時刻形式が不正です: {s}")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"時刻形式が不正です: {s}")
    if any(n < 0 for n in nums):
        raise ValueError("時刻は0以上で指定してください。")
    if len(nums) == 1:
        return nums[0]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    return nums[0] * 3600 + nums[1] * 60 + nums[2]


def _trim_media_with_ffmpeg(
    src_path: Path,
    dst_path: Path,
    start_sec: float | None,
    end_sec: float | None,
    out_fmt: str,
    threads: int,
) -> None:
    """ffmpeg で指定区間を切り抜き、MP4 または WEBM で出力する。"""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("区間切り抜きに必要な ffmpeg が見つかりません。")
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if start_sec is not None:
        cmd += ["-ss", f"{start_sec:.3f}"]
    cmd += ["-i", str(src_path)]
    if end_sec is not None:
        if start_sec is not None:
            dur = end_sec - start_sec
            if dur <= 0:
                raise ValueError("終了時刻は開始時刻より後にしてください。")
            cmd += ["-t", f"{dur:.3f}"]
        else:
            cmd += ["-to", f"{end_sec:.3f}"]

    if out_fmt == "webm":
        cmd += [
            "-c:v", "libvpx-vp9",
            "-crf", "32",
            "-b:v", "0",
            "-deadline", "good",
            "-cpu-used", "4",
            "-row-mt", "1",
            "-threads", str(threads),
            "-c:a", "libopus",
            "-b:a", "128k",
        ]
    else:
        cmd += [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "22",
            "-threads", str(threads),
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
        ]
    cmd.append(str(dst_path))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0 or not dst_path.exists():
        err_tail = (proc.stderr or "").strip()[-300:]
        raise RuntimeError(f"区間切り抜きに失敗しました: {err_tail}")


def run_download_job(job_id: str, url: str, preset: str, vpn_id: str = "", start_sec: float | None = None, end_sec: float | None = None, trim_format: str = "mp4") -> None:
    global is_busy, _wireproxy_proc
    tag = job_id[:8]

    with jobs_lock:
        job = JOBS[job_id]
        job.status = "downloading"

    dl_started_at = time.monotonic()
    low_speed_since: float | None = None
    low_speed_cancelled = False
    min_speed_bytes = int(os.environ.get("MIN_SPEED_BYTES", "500000"))  # 500 KB/s

    def progress_hook(d: dict) -> None:
        nonlocal low_speed_since, low_speed_cancelled
        now_m = time.monotonic()
        with jobs_lock:
            j = JOBS.get(job_id)
            if not j:
                return
            if j.cancelled:
                raise DownloadCancelled("ユーザーによりキャンセルされました。")
            st = d.get("status")
            if st == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                if total > 0:
                    j.progress = round((downloaded / total) * 100, 1)
                j.speed = _strip_ansi(d.get("_speed_str", ""))
                j.eta = _strip_ansi(d.get("_eta_str", ""))

                spd = d.get("speed")
                if spd is not None and (now_m - dl_started_at) >= 10.0:
                    if spd < min_speed_bytes:
                        if low_speed_since is None:
                            low_speed_since = now_m
                        elif (now_m - low_speed_since) >= 10.0:
                            j.cancelled = True
                            low_speed_cancelled = True
                            raise DownloadCancelled("ダウンロード速度が 500 KB/s 未満のまま 10 秒経過したため自動キャンセルしました。")
                    else:
                        low_speed_since = None
            elif st == "finished":
                low_speed_since = None
                j.status = "processing"
                j.progress = 99.0

    outtmpl = str(DOWNLOAD_DIR / f"{job_id}_%(id)s.%(ext)s")
    def _env_int(name: str, default: int) -> int:
        try:
            return max(0, int(os.environ.get(name, str(default)).strip()))
        except ValueError:
            return default

    ydl_opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "concurrent_fragment_downloads": max(1, _env_int("CONCURRENT_FRAGMENTS", 12)),
        "outtmpl": outtmpl,
        "max_filesize": MAX_FILESIZE_MB * 1024 * 1024,
        "progress_hooks": [progress_hook],
    }
    buffer_kb = _env_int("YTDLP_BUFFER_KB", 1024)
    if buffer_kb > 0:
        ydl_opts["buffersize"] = buffer_kb * 1024
    http_chunk_mb = _env_int("YTDLP_HTTP_CHUNK_MB", 10)
    if http_chunk_mb > 0:
        ydl_opts["http_chunk_size"] = http_chunk_mb * 1024 * 1024
    ffmpeg_threads = max(1, _env_int("FFMPEG_THREADS", 3))
    ydl_opts["postprocessor_args"] = {"ffmpeg": ["-threads", str(ffmpeg_threads)]}
    apply_proxy_if_needed(ydl_opts, url, vpn_id)

    if preset == "best_webm":
        # 可能ならネイティブ WEBM を優先し、非対応コーデック(H.264/AAC等)のときは自動で MP4 に結合する
        ydl_opts["format"] = "bv*[ext=webm]+ba[ext=webm]/bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b"
        ydl_opts["merge_output_format"] = "webm/mp4"
    elif preset == "best_mp4":
        ydl_opts["format"] = "bv*+ba/b"
        ydl_opts["merge_output_format"] = "mp4"
    elif preset == "1080p":
        ydl_opts["format"] = "bv*[height<=1080]+ba/b[height<=1080]/b"
        ydl_opts["merge_output_format"] = "mp4"
    elif preset == "720p":
        ydl_opts["format"] = "bv*[height<=720]+ba/b[height<=720]/b"
        ydl_opts["merge_output_format"] = "mp4"
    elif preset == "audio_mp3":
        ydl_opts["format"] = "ba/b"
        ydl_opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }]
    elif preset == "audio_m4a":
        ydl_opts["format"] = "ba[ext=m4a]/ba/b"
    else:
        with jobs_lock:
            job.status = "error"
            job.error = "不正なフォーマット指定です。"
        with process_lock:
            is_busy = False
        return

    if preset in ("best_webm", "best_mp4", "1080p", "720p", "audio_mp3") and not shutil.which("ffmpeg"):
        print(f"[{tag}] WARNING: ffmpeg not found in PATH! Video+audio merging may fail.", flush=True)

    target_path: Path | None = None
    info = None
    uploaded = None
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            print(
                f"[{tag}] selected format={info.get('format')} vcodec={info.get('vcodec')} acodec={info.get('acodec')}",
                flush=True,
            )
            video_title = info.get("title") or ""
            prepared = Path(ydl.prepare_filename(info))
        info = None

        matched = list(DOWNLOAD_DIR.glob(f"{job_id}_*"))
        target_path = matched[0] if matched else prepared
        if not target_path.exists():
            raise FileNotFoundError("ダウンロード後のファイルが見つかりませんでした。")

        if target_path.suffix.lower() == ".mkv" and start_sec is None and end_sec is None:
            mp4_path = DOWNLOAD_DIR / f"{job_id}_converted.mp4"
            if not shutil.which("ffmpeg"):
                raise RuntimeError(".mkv を .mp4 に変換するための ffmpeg が見つかりません。")
            with jobs_lock:
                job.status = "processing"
                job.progress = 99.0
                job.speed = ""
                job.eta = ""
            print(f"[{tag}] converting .mkv -> .mp4 (threads={ffmpeg_threads})", flush=True)
            cmd_copy = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(target_path),
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                str(mp4_path),
            ]
            proc = subprocess.run(cmd_copy, capture_output=True, text=True, timeout=1800)
            if proc.returncode != 0 or not mp4_path.exists():
                cmd_enc = [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(target_path),
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
                    "-threads", str(ffmpeg_threads),
                    "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart",
                    str(mp4_path),
                ]
                proc = subprocess.run(cmd_enc, capture_output=True, text=True, timeout=1800)
                if proc.returncode != 0 or not mp4_path.exists():
                    err_tail = (proc.stderr or "").strip()[-300:]
                    raise RuntimeError(f".mkv -> .mp4 変換に失敗しました: {err_tail}")
            try:
                if target_path != mp4_path and target_path.exists():
                    target_path.unlink()
            except Exception:
                pass
            target_path = mp4_path

        if start_sec is not None or end_sec is not None:
            out_ext = "webm" if trim_format == "webm" else "mp4"
            trimmed_path = DOWNLOAD_DIR / f"{job_id}_trimmed.{out_ext}"
            with jobs_lock:
                job.status = "processing"
                job.progress = 99.0
                job.speed = ""
                job.eta = ""
            print(f"[{tag}] trimming ({start_sec} -> {end_sec}) to {out_ext} with {ffmpeg_threads} threads", flush=True)
            _trim_media_with_ffmpeg(target_path, trimmed_path, start_sec, end_sec, out_ext, ffmpeg_threads)
            try:
                if target_path != trimmed_path and target_path.exists():
                    target_path.unlink()
            except Exception:
                pass
            target_path = trimmed_path

        if video_title:
            safe_title = sanitize_filename(video_title)[:180]
            clean_name = f"{safe_title}{target_path.suffix}"
        else:
            clean_name = sanitize_filename(target_path.name.removeprefix(f"{job_id}_"))

        with jobs_lock:
            job.status = "uploading"
            job.progress = 0.0
            job.speed = ""
            job.eta = ""
            job.filename = clean_name

        use_storage_vpn, storage_vpn_mode, storage_vpn_id, storage_custom = get_storage_vpn_settings()
        prev_vpn_id = _active_vpn_id
        switched_for_upload = False
        custom_proc = None
        upload_proxy_url = ""

        try:
            if use_storage_vpn:
                if storage_vpn_mode == "custom" and storage_custom:
                    if "[Interface]" in storage_custom:
                        # カスタム WireGuard 設定を一時起動 (既存 wireproxy は一時停止)
                        with _vpn_switch_lock:
                            if _wireproxy_proc is not None:
                                try:
                                    _wireproxy_proc.terminate()
                                    _wireproxy_proc.wait(timeout=3)
                                except Exception:
                                    try:
                                        _wireproxy_proc.kill()
                                    except Exception:
                                        pass
                                _wireproxy_proc = None
                            bin_path = _ensure_wireproxy_binary()
                            c_conf = Path("/tmp/wireproxy_storage_custom.conf")
                            c_conf.write_text(_normalize_wg_conf(storage_custom, 1080), encoding="utf-8")
                            custom_proc = subprocess.Popen(
                                [str(bin_path), "-c", str(c_conf)],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                            time.sleep(1.5)
                        switched_for_upload = True
                        upload_proxy_url = "socks5h://127.0.0.1:1080"
                    else:
                        upload_proxy_url = storage_custom
                elif storage_vpn_mode == "auto" and VPN_PROFILES:
                    chosen_id, _ = select_best_upload_vpn(prev_vpn_id)
                    if chosen_id != prev_vpn_id:
                        switched_for_upload = True
                elif storage_vpn_mode == "slot" and storage_vpn_id in VPN_PROFILES:
                    if storage_vpn_id != _active_vpn_id or not (_wireproxy_proc and _wireproxy_proc.poll() is None):
                        select_country_with_failover(storage_vpn_id)
                        switched_for_upload = True
                elif VPN_PROFILES and not (_wireproxy_proc and _wireproxy_proc.poll() is None):
                    target_vpn = _active_vpn_id if _active_vpn_id in VPN_PROFILES else next(iter(VPN_PROFILES))
                    select_country_with_failover(target_vpn)

            if use_storage_vpn:
                last_exc: Exception | None = None
                for attempt in range(1, 4):
                    try:
                        uploaded = upload_to_storage_to(
                            job_id,
                            target_path,
                            clean_name,
                            expiry_days=STORAGE_TO_EXPIRY_DAYS,
                            use_vpn=True,
                            proxy_url=upload_proxy_url,
                        )
                        last_exc = None
                        break
                    except DownloadCancelled:
                        raise
                    except requests.exceptions.RequestException as exc:
                        last_exc = exc
                        print(f"[{tag}] storage.to upload attempt {attempt}/3 failed: {exc}", flush=True)
                        if attempt < 3:
                            time.sleep(1.5)
                if last_exc is not None:
                    if switched_for_upload and prev_vpn_id and prev_vpn_id in VPN_PROFILES:
                        print(f"[{tag}] falling back to previous VPN slot {prev_vpn_id}", flush=True)
                        if custom_proc is not None:
                            try:
                                custom_proc.terminate()
                                custom_proc.wait(timeout=3)
                            except Exception:
                                try:
                                    custom_proc.kill()
                                except Exception:
                                    pass
                            custom_proc = None
                        select_country_with_failover(prev_vpn_id)
                        switched_for_upload = False
                        uploaded = upload_to_storage_to(
                            job_id,
                            target_path,
                            clean_name,
                            expiry_days=STORAGE_TO_EXPIRY_DAYS,
                            use_vpn=True,
                            proxy_url="",
                        )
                    else:
                        raise last_exc
            else:
                uploaded = upload_to_storage_to(
                    job_id,
                    target_path,
                    clean_name,
                    expiry_days=STORAGE_TO_EXPIRY_DAYS,
                    use_vpn=False,
                    proxy_url="",
                )
        finally:
            if custom_proc is not None:
                try:
                    custom_proc.terminate()
                    custom_proc.wait(timeout=3)
                except Exception:
                    try:
                        custom_proc.kill()
                    except Exception:
                        pass
            if switched_for_upload and prev_vpn_id and prev_vpn_id in VPN_PROFILES:
                if custom_proc is not None or prev_vpn_id != _active_vpn_id:
                    switch_wireproxy(prev_vpn_id)

        with jobs_lock:
            job.status = "done"
            job.progress = 100.0
            job.speed = ""
            job.share_url = uploaded.get("url", "")
            job.expires_at = uploaded.get("expires_at", "")
            job.human_size = uploaded.get("human_size", "")
    except DownloadCancelled as exc:
        msg = str(exc) or "キャンセルされました。"
        print(f"[{tag}] cancelled: {msg}", flush=True)
        if low_speed_cancelled and _active_vpn_id in VPN_PROFILES:
            failed_id = _active_vpn_id
            target_country = VPN_PROFILES[failed_id]["country"]
            others = [
                p["id"]
                for p in sorted(VPN_PROFILES.values(), key=lambda x: int(x["id"]))
                if p["country"] == target_country and p["id"] != failed_id
            ]
            switched_to = ""
            for cand_id in others:
                _wireproxy_logs.clear()
                switch_wireproxy(cand_id)
                ping_ms = _measure_active_ping(attempts=1, timeout=4.0)
                _record_vpn_status(cand_id, ping_ms)
                if ping_ms is not None:
                    switched_to = f"{VPN_PROFILES[cand_id]['label']} ({ping_ms}ms)"
                    print(f"[{tag}] low-speed failover -> {switched_to}", flush=True)
                    break
            if switched_to:
                msg = f"{msg} 別の接続可能なサーバー（{switched_to}）へ切り替えました。"
            elif others:
                switch_wireproxy(failed_id)
        with jobs_lock:
            job.status = "cancelled"
            job.error = msg
    except Exception as exc:
        print(f"[{tag}] error: {exc}", flush=True)
        with jobs_lock:
            job.status = "error"
            job.error = _summarize_user_error(exc, "処理に失敗しました")
    finally:
        for leftover in DOWNLOAD_DIR.glob(f"{job_id}_*"):
            try:
                leftover.unlink()
            except OSError:
                pass
        if target_path and target_path.exists():
            try:
                target_path.unlink()
            except OSError:
                pass

        del info, uploaded, target_path
        with jobs_lock:
            old_ids = [jid for jid in JOBS if jid != job_id]
            for jid in old_ids:
                JOBS.pop(jid, None)
        gc.collect()

        with process_lock:
            is_busy = False


# ==============================================================================
# 5. ルーティング
# ==============================================================================
@app.get("/favicon.svg")
def serve_favicon_svg():
    svg_path = BASE_DIR / "favicon.svg"
    if svg_path.exists():
        return send_file(svg_path, mimetype="image/svg+xml")
    return make_response("", 204)


@app.get("/favicon.ico")
@app.get("/favicon.png")
@app.get("/apple-touch-icon.png")
def serve_favicon():
    for name in ("favicon.ico", "favicon.png", "icon.png"):
        icon_path = BASE_DIR / name
        if icon_path.exists():
            return send_file(icon_path)
    return make_response("", 204)


@app.get("/")
def index():
    return render_template(
        "index.html",
        max_mb=MAX_FILESIZE_MB,
        expiry_days=STORAGE_TO_EXPIRY_DAYS,
        is_admin=_is_admin_authenticated(),
    )


ADMIN_HTML = r"""<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>機能管理設定 (天気・地震)</title>
  <link rel="icon" type="image/svg+xml" href="./favicon.svg?v=3" />
  <style>
    body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Hiragino Sans", "Noto Sans JP", sans-serif; background: #0f172a; color: #f1f5f9; padding: 2rem 1rem; }
    .wrap { max-width: 520px; margin: 0 auto; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 14px; padding: 1.5rem; margin-top: 1rem; }
    h1 { margin: 0 0 0.5rem 0; font-size: 1.35rem; }
    a { color: #60a5fa; text-decoration: none; font-size: 0.9rem; }
    label { display: block; font-size: 0.9rem; color: #cbd5e1; margin-top: 0.85rem; }
    input[type="text"], input[type="password"] { width: 100%; box-sizing: border-box; margin-top: 0.35rem; padding: 0.65rem 0.75rem; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #f8fafc; font-size: 0.95rem; }
    button { margin-top: 1rem; padding: 0.65rem 1.2rem; border: none; border-radius: 8px; background: #3b82f6; color: #fff; font-weight: 600; cursor: pointer; font-size: 0.95rem; }
    button.secondary { background: #475569; }
    .row { display: flex; justify-content: space-between; align-items: center; padding: 0.85rem 0; border-bottom: 1px solid #334155; }
    .row:last-of-type { border-bottom: none; }
    .msg { margin-top: 0.85rem; font-size: 0.9rem; color: #fbbf24; }
    .ok { color: #4ade80; }
    input[type="checkbox"] { width: 1.25rem; height: 1.25rem; accent-color: #3b82f6; cursor: pointer; }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>天気・地震 機能管理</h1>
    <a href="/">← ダウンローダー</a> / <a href="/eew">地震モニター</a>
    <div id="login-card" class="card" style="display:none;">
      <div id="not-configured" class="msg" style="display:none;">環境変数 <code>ADMIN_PASSWORD</code> が未設定のためログインできません。</div>
      <form id="login-form">
        <label>ユーザー名<input type="text" id="username" autocomplete="username" value="admin" required /></label>
        <label>パスワード<input type="password" id="password" autocomplete="current-password" required /></label>
        <button type="submit">ログイン</button>
      </form>
      <div id="login-msg" class="msg"></div>
    </div>
    <div id="panel-card" class="card" style="display:none;">
      <div class="row">
        <div>
          <strong>天気連携 (Scratch Open-Meteo)</strong><br />
          <span style="font-size:0.82rem;color:#94a3b8;">オフにすると lat/lon 更新に応答しません</span>
        </div>
        <input type="checkbox" id="toggle-weather" />
      </div>
      <div class="row">
        <div>
          <strong>地震モニター &amp; Scratch 地震通知 (☁ eq)</strong><br />
          <span style="font-size:0.82rem;color:#94a3b8;">オフにすると地震受信記録と変数更新を停止します</span>
        </div>
        <input type="checkbox" id="toggle-eew" />
      </div>
      <div class="row">
        <div>
          <strong>storage.to アップロードに VPN を使用</strong><br />
          <span style="font-size:0.82rem;color:#94a3b8;">ブロック対策用。オフ時は最速の直接アップロードになります</span>
        </div>
        <input type="checkbox" id="toggle-storage-vpn" />
      </div>
      <div class="row" style="display:block;">
        <label style="margin:0;">アップロード用 VPN モード
          <select id="select-storage-mode" style="width:100%;margin-top:0.35rem;padding:0.55rem 0.7rem;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#f8fafc;">
            <option value="current">現在の VPN をそのまま使う</option>
            <option value="auto">自動選択 (速い/繋がる VPN を自動で選ぶ)</option>
            <option value="slot">登録済み VPN から指定</option>
            <option value="custom">自分で指定する (プロキシURL / WireGuard設定)</option>
          </select>
        </label>
        <div id="storage-slot-wrap" style="margin-top:0.75rem;display:none;">
          <label style="margin:0;">登録済み VPN スロット
            <select id="select-storage-vpn" style="width:100%;margin-top:0.35rem;padding:0.55rem 0.7rem;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#f8fafc;"></select>
          </label>
        </div>
        <div id="storage-custom-wrap" style="margin-top:0.75rem;display:none;">
          <label style="margin:0;">カスタムプロキシ URL または WireGuard 設定
            <textarea id="input-storage-custom" rows="3" placeholder="socks5h://host:port または http://host:port または [Interface] ..." style="width:100%;box-sizing:border-box;margin-top:0.35rem;padding:0.55rem 0.7rem;border-radius:8px;border:1px solid #334155;background:#0f172a;color:#f8fafc;font-family:monospace;font-size:0.85rem;"></textarea>
          </label>
        </div>
      </div>
      <button id="save-btn">設定を保存</button>
      <button id="logout-btn" class="secondary" style="margin-left:0.5rem;">ログアウト</button>
      <div id="panel-msg" class="msg"></div>
    </div>
  </div>
  <script>
    async function loadState() {
      const res = await fetch("/api/admin/features");
      const data = await res.json();
      if (!data.authenticated) {
        document.getElementById("login-card").style.display = "block";
        document.getElementById("panel-card").style.display = "none";
        document.getElementById("not-configured").style.display = data.auth_configured ? "none" : "block";
      } else {
        document.getElementById("login-card").style.display = "none";
        document.getElementById("panel-card").style.display = "block";
        document.getElementById("toggle-weather").checked = !!data.weather_enabled;
        document.getElementById("toggle-eew").checked = !!data.eew_enabled;
        document.getElementById("toggle-storage-vpn").checked = !!data.storage_use_vpn;
        const modeSel = document.getElementById("select-storage-mode");
        modeSel.value = data.storage_vpn_mode || "current";
        const sel = document.getElementById("select-storage-vpn");
        sel.innerHTML = "";
        for (const v of (data.vpns || [])) {
          const opt = document.createElement("option");
          opt.value = v.id;
          opt.textContent = `${v.label} (${v.country}, slot ${v.id})`;
          sel.appendChild(opt);
        }
        if (data.storage_vpn_id) sel.value = data.storage_vpn_id;
        document.getElementById("input-storage-custom").value = data.storage_custom_proxy || "";
        updateStorageModeUI();
      }
    }
    document.getElementById("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const msg = document.getElementById("login-msg");
      msg.textContent = "";
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: document.getElementById("username").value,
          password: document.getElementById("password").value,
        }),
      });
      const data = await res.json();
      if (!res.ok) { msg.textContent = data.error || "ログイン失敗"; return; }
      document.getElementById("password").value = "";
      loadState();
    });
    document.getElementById("save-btn").addEventListener("click", async () => {
      const msg = document.getElementById("panel-msg");
      msg.className = "msg";
      const res = await fetch("/api/admin/features", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          weather_enabled: document.getElementById("toggle-weather").checked,
          eew_enabled: document.getElementById("toggle-eew").checked,
          storage_use_vpn: document.getElementById("toggle-storage-vpn").checked,
          storage_vpn_mode: document.getElementById("select-storage-mode").value,
          storage_vpn_id: document.getElementById("select-storage-vpn").value,
          storage_custom_proxy: document.getElementById("input-storage-custom").value,
        }),
      });
      const data = await res.json();
      if (!res.ok) { msg.textContent = data.error || "保存失敗"; return; }
      msg.className = "msg ok";
      msg.textContent = "保存しました";
    });
    document.getElementById("logout-btn").addEventListener("click", async () => {
      await fetch("/api/auth/logout", { method: "POST" });
      loadState();
    });
    function updateStorageModeUI() {
      const m = document.getElementById("select-storage-mode").value;
      document.getElementById("storage-slot-wrap").style.display = m === "slot" ? "block" : "none";
      document.getElementById("storage-custom-wrap").style.display = m === "custom" ? "block" : "none";
    }
    document.getElementById("select-storage-mode").addEventListener("change", updateStorageModeUI);
    loadState();
  </script>
</body>
</html>
"""


@app.get("/admin")
def admin_page():
    return render_template_string(ADMIN_HTML)


@app.post("/api/auth/login")
def admin_login():
    if not check_rate_limit(get_client_ip()):
        return jsonify({"error": "リクエストが多すぎます。少し待ってから再試行してください。"}), 429
    if not ADMIN_PASSWORD:
        return jsonify({"error": "環境変数 ADMIN_PASSWORD が設定されていません。"}), 503
    payload = request.get_json(silent=True) or {}
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    if not _check_admin_credentials(username, password):
        return jsonify({"error": "ユーザー名またはパスワードが違います。"}), 401
    session["admin_auth"] = True
    return jsonify({"authenticated": True})


@app.post("/api/auth/logout")
def admin_logout():
    session.clear()
    return jsonify({"authenticated": False})


@app.get("/api/admin/features")
def get_admin_features():
    if not _is_admin_authenticated():
        return jsonify({"authenticated": False, "auth_configured": bool(ADMIN_PASSWORD)})
    use_svpn, svpn_mode, svpn_id, svpn_custom = get_storage_vpn_settings()
    vpn_list = [
        {"id": pr["id"], "label": pr["label"], "country": pr["country"]}
        for pr in sorted(VPN_PROFILES.values(), key=lambda x: int(x["id"]))
    ]
    return jsonify({
        "authenticated": True,
        "weather_enabled": is_weather_enabled(),
        "eew_enabled": is_eew_enabled(),
        "storage_use_vpn": use_svpn,
        "storage_vpn_mode": svpn_mode,
        "storage_vpn_id": svpn_id,
        "storage_custom_proxy": svpn_custom,
        "vpns": vpn_list,
    })


@app.post("/api/admin/features")
def update_admin_features():
    if not _is_admin_authenticated():
        return jsonify({"error": "認証が必要です。"}), 401
    payload = request.get_json(silent=True) or {}
    w = payload.get("weather_enabled") if "weather_enabled" in payload else None
    e = payload.get("eew_enabled") if "eew_enabled" in payload else None
    sv = payload.get("storage_use_vpn") if "storage_use_vpn" in payload else None
    sm = payload.get("storage_vpn_mode") if "storage_vpn_mode" in payload else None
    sid = payload.get("storage_vpn_id") if "storage_vpn_id" in payload else None
    sc = payload.get("storage_custom_proxy") if "storage_custom_proxy" in payload else None
    updated = set_feature_flags(weather_enabled=w, eew_enabled=e, storage_use_vpn=sv, storage_vpn_mode=sm, storage_vpn_id=sid, storage_custom_proxy=sc)
    return jsonify({"authenticated": True, **updated})


@app.get("/eew")
def eew_page():
    return render_template_string(EEW_HTML)


@app.get("/api/eew")
def eew_api():
    with _eew_lock:
        items = list(_eew_events)
    return jsonify({"enabled": is_eew_enabled(), "mode": _eew_mode, "running": _eew_running, "events": items})


@app.get("/api/vpns")
def list_vpns():
    none_entry = {
        "id": "none",
        "label": "🚫 なし (直接接続)",
        "country": "NONE",
        "country_name": "🚫 なし (直接接続)",
        "active": False,
        "ping_ms": None,
        "level": 5,
        "status_text": "直接接続 (VPNなし)",
        "color": "#94a3b8",
    }
    if not VPN_PROFILES:
        return jsonify({"vpns": [none_entry], "active": "none"})

    active_ping = _measure_active_ping() if (_wireproxy_proc and _wireproxy_proc.poll() is None) else None
    if _active_vpn_id:
        _record_vpn_status(_active_vpn_id, active_ping)

    # 国別に1つだけ代表サーバーを返す
    seen_countries: dict[str, dict] = {}
    for prof in sorted(VPN_PROFILES.values(), key=lambda x: int(x["id"])):
        cc = prof["country"]
        if cc not in seen_countries or prof["id"] == _active_vpn_id:
            seen_countries[cc] = prof

    results = []
    for prof in sorted(seen_countries.values(), key=lambda x: int(x["id"])):
        is_active = prof["id"] == _active_vpn_id
        cached = _vpn_last_status.get(prof["id"])
        if cached:
            level = cached["level"]
            status_text = cached["status_text"]
            color = cached["color"]
            ping_ms = cached["ping_ms"]
        else:
            level, status_text, color = 0, "待機中", "#94a3b8"
            ping_ms = None
        results.append({
            "id": prof["id"],
            "label": prof["country_name"],
            "country": prof["country"],
            "country_name": prof["country_name"],
            "active": is_active,
            "ping_ms": ping_ms,
            "level": level,
            "status_text": status_text,
            "color": color,
        })
    results.append(none_entry)
    return jsonify({"vpns": results, "active": _active_vpn_id})


def select_best_upload_vpn(prefer_id: str = "") -> tuple[str, int | None]:
    """全 VPN スロットから応答の速い・繋がるサーバーを自動で選択する"""
    if not VPN_PROFILES:
        return _active_vpn_id, None

    # 1) 現在アクティブで生存中ならまずそれを軽く確認
    if prefer_id and prefer_id in VPN_PROFILES and _active_vpn_id == prefer_id and _wireproxy_proc and _wireproxy_proc.poll() is None:
        ping_ms = _measure_active_ping(attempts=1, timeout=4.0)
        _record_vpn_status(prefer_id, ping_ms)
        if ping_ms is not None:
            return prefer_id, ping_ms

    # 2) キャッシュされた ping が速い順 → 未計測 → 直近失敗 の順に試行
    def _sort_key(prof: dict) -> tuple[int, int, int]:
        st = _vpn_last_status.get(prof["id"])
        if st and st.get("ping_ms") is not None:
            return (0, int(st["ping_ms"]), int(prof["id"]))
        if not st:
            return (1, 99999, int(prof["id"]))
        return (2, 99999, int(prof["id"]))

    candidates = [
        p["id"]
        for p in sorted(VPN_PROFILES.values(), key=_sort_key)
        if p["id"] != prefer_id or not (_active_vpn_id == prefer_id and _wireproxy_proc and _wireproxy_proc.poll() is None)
    ]
    last_id = _active_vpn_id
    for cand_id in candidates:
        last_id = cand_id
        _wireproxy_logs.clear()
        switch_wireproxy(cand_id)
        ping_ms = _measure_active_ping(attempts=3, timeout=4.0)  # 初回 + 2回再試行
        _record_vpn_status(cand_id, ping_ms)
        if ping_ms is not None:
            print(f"[vpn] auto upload VPN selected: {VPN_PROFILES[cand_id]['label']} (slot {cand_id}, {ping_ms}ms)", flush=True)
            return cand_id, ping_ms
    return last_id, None


def select_country_with_failover(vpn_id: str) -> tuple[str, int | None]:
    if vpn_id not in VPN_PROFILES:
        return _active_vpn_id, None
    target_country = VPN_PROFILES[vpn_id]["country"]
    same_country = [
        p["id"]
        for p in sorted(VPN_PROFILES.values(), key=lambda x: int(x["id"]))
        if p["country"] == target_country
    ]
    candidates = same_country  # 常に若いスロット番号(1=自宅など)から優先接続
    last_id = vpn_id
    for idx, cand_id in enumerate(candidates):
        last_id = cand_id
        _wireproxy_logs.clear()
        switch_wireproxy(cand_id)
        ping_ms = _measure_active_ping(attempts=1, timeout=4.0)
        _record_vpn_status(cand_id, ping_ms)
        if ping_ms is not None:
            if idx > 0:
                print(f"[vpn] failover succeeded on {VPN_PROFILES[cand_id]['label']} (slot {cand_id}, {ping_ms}ms)", flush=True)
            return cand_id, ping_ms
    return last_id, None


@app.post("/api/vpns/select")
def select_vpn():
    with process_lock:
        if is_busy:
            return jsonify({"error": "動画処理中は VPN を切り替えられません。"}), 409

    payload = request.get_json(silent=True) or {}
    vpn_id = str(payload.get("vpn") or "").strip()
    if vpn_id == "none":
        return jsonify({
            "active": "none",
            "ping_ms": None,
            "level": 5,
            "status_text": "直接接続 (VPNなし)",
            "color": "#94a3b8",
        })
    if vpn_id not in VPN_PROFILES:
        return jsonify({"error": "指定された VPN サーバーが見つかりません。"}), 404

    _, ping_ms = select_country_with_failover(vpn_id)
    info = _record_vpn_status(_active_vpn_id, ping_ms)
    return jsonify({
        "active": _active_vpn_id,
        "ping_ms": info["ping_ms"],
        "level": info["level"],
        "status_text": info["status_text"],
        "color": info["color"],
    })


@app.get("/terms")
def terms_page():
    service_name = os.environ.get("SERVICE_NAME", "本サービス").strip() or "本サービス"
    contact = os.environ.get("TERMS_CONTACT", "").strip()
    contact_html = (
        f"権利侵害の申告や削除依頼は {contact} までご連絡ください。"
        if contact
        else "権利侵害の申告や削除依頼は運営者までご連絡ください。"
    )
    html = f"""<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>利用規約</title>
  <style>
    :root {{ color-scheme: dark; }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      padding: 40px 16px 64px;
      background:
        radial-gradient(880px 460px at 15% -10%, rgba(59, 130, 246, 0.22), transparent 60%),
        radial-gradient(720px 420px at 90% 5%, rgba(6, 182, 212, 0.16), transparent 60%),
        #050a14;
      color: #f8fafc;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Hiragino Sans", "Noto Sans JP", sans-serif;
      line-height: 1.75;
    }}
    .wrap {{
      max-width: 780px;
      margin: 0 auto;
      background: rgba(15, 23, 42, 0.78);
      backdrop-filter: blur(18px);
      -webkit-backdrop-filter: blur(18px);
      border: 1px solid rgba(148, 163, 184, 0.18);
      border-radius: 20px;
      padding: 32px 28px;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.06);
    }}
    h1 {{
      font-size: 26px;
      margin: 0 0 10px;
      font-weight: 800;
      background: linear-gradient(120deg, #f8fafc 20%, #93c5fd 65%, #5eead4 100%);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
    }}
    h2 {{
      font-size: 15px;
      margin: 24px 0 8px;
      padding: 6px 12px;
      border-left: 3px solid #38bdf8;
      background: rgba(56, 189, 248, 0.07);
      border-radius: 0 8px 8px 0;
      color: #e0f2fe;
    }}
    p, li {{ font-size: 14px; color: #cbd5e1; }}
    ol {{ padding-left: 22px; margin: 6px 0 0; }}
    li {{ margin-bottom: 4px; }}
    a {{ color: #7dd3fc; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .meta {{
      margin-top: 28px;
      padding-top: 16px;
      border-top: 1px solid rgba(148, 163, 184, 0.18);
      font-size: 12px;
      color: #94a3b8;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1>利用規約</h1>
    <p>本規約は、{service_name}（以下「本サービス」）の利用条件を定めるものです。ユーザーは本サービスを利用した時点で、本規約に同意したものとみなします。</p>

    <h2>第1条（サービス内容と自己責任）</h2>
    <ol>
      <li>本サービスは、ユーザーが指定した URL のメディアデータを処理し、一時的な共有リンクを発行するツールです。</li>
      <li>ユーザーは、本サービスを通じて処理するすべてのコンテンツについて、著作権・利用規約・その他適用される法令を遵守する責任を負います。</li>
    </ol>

    <h2>第2条（禁止事項）</h2>
    <ol>
      <li>著作権、著作隣接権、プライバシー権、その他の権利を侵害する行為</li>
      <li>違法なコンテンツ、児童ポルノ、マルウェア、公序良俗に反するコンテンツの取得・共有</li>
      <li>対象サイトまたは本サービスの利用規約・アクセス制限を不当に回避・妨害する行為</li>
      <li>過度な連続アクセスや負荷をかける行為、自動化ツールによる不正利用</li>
      <li>発行された共有リンクを不特定多数へ無断配布・再公開する行為</li>
    </ol>

    <h2>第3条（共有リンクの管理および削除）</h2>
    <ol>
      <li>本サービスにより発行された共有リンクおよび関連データは運営者によって管理されており、<strong>運営者の判断により、理由のいかんを問わずいつでも予告なく無効化・削除できるもの</strong>とします。</li>
      <li>共有リンクの有効期限やダウンロード回数制限は、システムまたは外部ストレージ（storage.to）の仕様により予告なく変更・失効することがあります。</li>
      <li>権利者または第三者から削除要請・違反通報があった場合、運営者は速やかに該当リンクを削除します。</li>
    </ol>

    <h2>第4条（サービスの変更・中断・終了）</h2>
    <p>運営者は、保守点検、外部サービスの仕様変更、障害、その他やむを得ない事情により、予告なく本サービスの全部または一部を変更・中断・終了することができます。</p>

    <h2>第5条（免責事項）</h2>
    <ol>
      <li>運営者は、本サービスの完全性、正確性、継続性、特定目的への適合性を保証しません。</li>
      <li>本サービスの利用または利用不能、リンクの削除・失効、第三者との紛争によってユーザーまたは第三者に生じた損害について、運営者は法令で認められる範囲で一切の責任を負いません。</li>
    </ol>

    <h2>第6条（規約の変更）</h2>
    <p>運営者は、必要に応じて本規約を変更できます。変更後の規約は本サービス上に掲載した時点から効力を生じるものとします。</p>

    <h2>第7条（準拠法・お問い合わせ）</h2>
    <ol>
      <li>本規約は日本法に準拠し、日本法に従って解釈されます。</li>
      <li>{contact_html}</li>
    </ol>

    <div class="meta">
      <span>最終改定日：2026年12月30日</span>
      <a href="/">← トップへ戻る</a>
    </div>
  </div>
</body>
</html>"""
    return Response(html, mimetype="text/html; charset=utf-8")


@app.get("/healthz")
def healthz():
    with process_lock:
        busy = is_busy
    wp_alive = bool(_wireproxy_proc and _wireproxy_proc.poll() is None)
    return jsonify({
        "status": "ok",
        "busy": busy,
        "wireproxy": wp_alive,
        "active_vpn": _active_vpn_id,
        "vpn_count": len(VPN_PROFILES),
        "wireproxy_logs": list(_wireproxy_logs)[-5:],
        "last_ping_error": _last_ping_error,
        "storage_max_downloads": STORAGE_MAX_DOWNLOADS,
        "eew": {"enabled": is_eew_enabled(), "running": _eew_running, "mode": _eew_mode, "count": len(_eew_events)},
        "scratch_weather": {
            "enabled": bool(os.environ.get("TURBOWARP_PROJECT_ID", "").strip() or os.environ.get("SCRATCH_PROJECT_ID", "").strip()) and is_weather_enabled(),
            "running": _scratch_running,
        },
    })


@app.post("/api/info")
def get_video_info():
    with process_lock:
        if is_busy:
            return jsonify({"error": "現在ほかのユーザーが処理中です。完了とメモリ解放までお待ちください。"}), 503

    if not check_rate_limit(get_client_ip()):
        return jsonify({"error": "リクエストが多すぎます。少し待ってから再試行してください。"}), 429

    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    vpn_id = str(payload.get("vpn") or "").strip()
    ok, err = is_safe_public_url(url)
    if not ok:
        return jsonify({"error": err}), 400

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 20,
    }
    apply_proxy_if_needed(ydl_opts, url, vpn_id)
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
        res = {
            "title": info.get("title"),
            "uploader": info.get("uploader"),
            "duration": info.get("duration"),
            "thumbnail": info.get("thumbnail"),
        }
        del info
        gc.collect()
        return jsonify(res)
    except Exception as exc:
        print(f"[info] error: {exc}", flush=True)
        return jsonify({"error": _summarize_user_error(exc, "動画情報の取得に失敗しました")}), 400


@app.post("/api/download")
def start_download():
    global is_busy

    if not check_rate_limit(get_client_ip()):
        return jsonify({"error": "リクエストが多すぎます。少し待ってから再試行してください。"}), 429

    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    preset = payload.get("preset", "best_webm")
    vpn_id = str(payload.get("vpn") or "").strip()
    try:
        start_sec = _parse_time_seconds(payload.get("start_time"))
        end_sec = _parse_time_seconds(payload.get("end_time"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        return jsonify({"error": "終了時刻は開始時刻より後にしてください。"}), 400
    raw_trim_fmt = str(payload.get("trim_format") or "").strip().lower()
    if raw_trim_fmt in ("mp4", "webm"):
        trim_format = raw_trim_fmt
    else:
        trim_format = "webm" if preset == "best_webm" else "mp4"

    ok, err = is_safe_public_url(url)
    if not ok:
        return jsonify({"error": err}), 400

    with process_lock:
        if is_busy:
            return jsonify({"error": "現在ほかのユーザーが処理中です。完了とメモリ解放までお待ちください。"}), 503
        is_busy = True

    job_id = uuid.uuid4().hex
    with jobs_lock:
        JOBS[job_id] = DownloadJob(job_id=job_id)

    try:
        executor.submit(run_download_job, job_id, url, preset, vpn_id, start_sec, end_sec, trim_format)
    except Exception as exc:
        with process_lock:
            is_busy = False
        return jsonify({"error": f"ジョブの開始に失敗しました: {exc}"}), 500

    return jsonify({"job_id": job_id}), 202


@app.post("/api/cancel/<job_id>")
def cancel_job(job_id: str):
    with jobs_lock:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"error": "ジョブが見つかりません。"}), 404
        if job.status in ("done", "error", "cancelled"):
            return jsonify({"status": job.status})
        job.cancelled = True
        return jsonify({"status": "cancelling"})


@app.get("/api/status/<job_id>")
def job_status(job_id: str):
    with jobs_lock:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"error": "ジョブが見つかりません。"}), 404
        return jsonify({
            "job_id": job.job_id,
            "status": job.status,
            "progress": job.progress,
            "speed": job.speed,
            "eta": job.eta,
            "filename": job.filename,
            "share_url": job.share_url,
            "expires_at": job.expires_at,
            "human_size": job.human_size,
            "error": job.error,
        })
