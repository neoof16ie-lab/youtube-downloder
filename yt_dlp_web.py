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

from flask import Flask, jsonify, make_response, render_template, render_template_string, request, send_file, session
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


TURBOWARP_CLOUD_WS = "wss://clouddata.turbowarp.org"


def _run_scratch_loop() -> None:
    """TurboWarp Cloud (wss://clouddata.turbowarp.org) に認証なしで接続し、天気・地震変数を同期する"""
    global _scratch_running, _scratch_error
    import websocket

    cloud_ws_url = os.environ.get("TURBOWARP_CLOUD_WS", TURBOWARP_CLOUD_WS).strip() or TURBOWARP_CLOUD_WS
    project_id = (
        os.environ.get("TURBOWARP_PROJECT_ID", "").strip()
        or os.environ.get("SCRATCH_PROJECT_ID", "").strip()
    )
    eq_project_id = (
        os.environ.get("TURBOWARP_EQ_PROJECT_ID", "").strip()
        or os.environ.get("SCRATCH_EQ_PROJECT_ID", "").strip()
        or project_id
    )
    tw_username = (
        os.environ.get("TURBOWARP_USERNAME", "").strip()
        or os.environ.get("SCRATCH_USERNAME", "").strip()
        or "tw_backend"
    )
    # TurboWarp ユーザー名は英数字と _ - のみ・長さ制限に収める
    tw_username = re.sub(r"[^A-Za-z0-9_-]", "", tw_username)[:20] or "tw_backend"

    lat_var = os.environ.get("SCRATCH_LAT_VAR", "lat").strip().lstrip("☁ ")
    lon_var = os.environ.get("SCRATCH_LON_VAR", "lon").strip().lstrip("☁ ")
    weather_var = os.environ.get("SCRATCH_WEATHER_VAR", "weather").strip().lstrip("☁ ")
    temp_var = os.environ.get("SCRATCH_TEMP_VAR", "temp").strip().lstrip("☁ ")
    weather_now_var = os.environ.get("SCRATCH_WEATHER_NOW_VAR", "weather_now").strip().lstrip("☁ ")
    eq_var = os.environ.get("SCRATCH_EQ_VAR", "eq").strip().lstrip("☁ ")

    send_lock = threading.Lock()
    active_ws_ref: list = [None]
    active_eq_ws_ref: list = [None]

    def _tw_send_set(ws_obj, pid: str, var_name: str, value) -> None:
        if ws_obj is None or not pid:
            return
        name = var_name if var_name.startswith("☁ ") else f"☁ {var_name}"
        payload = json.dumps({
            "method": "set",
            "user": tw_username,
            "project_id": str(pid),
            "name": name,
            "value": str(value),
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
                        now_pack = encode_weather_now(raw_data)
                        daily_packs = encode_weather_daily_chunks(raw_data)
                        _tw_send_set(ws, main_pid, weather_var, simple_code)
                        time.sleep(0.15)
                        _tw_send_set(ws, main_pid, temp_var, encoded_temp)
                        time.sleep(0.15)
                        _tw_send_set(ws, main_pid, weather_now_var, now_pack)
                        for idx, d_pack in enumerate(daily_packs, start=1):
                            time.sleep(0.15)
                            _tw_send_set(ws, main_pid, f"daily_{idx}", d_pack)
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
            with file_path.open("rb") as pf:
                reader = ProgressFileSliceReader(pf, offset, part_len, on_bytes_sent)
                put_resp = sess.put(
                    part_urls[part_num],
                    data=reader,
                    headers={"Content-Length": str(part_len)},
                    proxies=proxies,
                    timeout=(15, 180),
                )
            if not put_resp.ok:
                raise RuntimeError(f"Part {part_num} PUT failed ({put_resp.status_code})")
            print(f"[{tag}] storage.to part {part_num}/{total_parts} done", flush=True)
            return {"partNumber": part_num, "etag": put_resp.headers.get("ETag", "")}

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
    if expiry_resp.ok:
        exp_data = safe_json(expiry_resp)
        if exp_data.get("file", {}).get("expires_at"):
            file_info["expires_at"] = exp_data["file"]["expires_at"]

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


def run_download_job(job_id: str, url: str, preset: str, vpn_id: str = "") -> None:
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
                j.speed = d.get("_speed_str", "").strip()
                j.eta = d.get("_eta_str", "").strip()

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
    ydl_opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "concurrent_fragment_downloads": int(os.environ.get("CONCURRENT_FRAGMENTS", "12")),
        "outtmpl": outtmpl,
        "max_filesize": MAX_FILESIZE_MB * 1024 * 1024,
        "progress_hooks": [progress_hook],
    }
    apply_proxy_if_needed(ydl_opts, url, vpn_id)

    if preset == "best_mp4":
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

    if preset in ("best_mp4", "1080p", "720p", "audio_mp3") and not shutil.which("ffmpeg"):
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
            job.error = f"処理に失敗しました: {exc}"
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
        return jsonify({"error": f"動画情報の取得に失敗しました: {exc}"}), 400


@app.post("/api/download")
def start_download():
    global is_busy

    if not check_rate_limit(get_client_ip()):
        return jsonify({"error": "リクエストが多すぎます。少し待ってから再試行してください。"}), 429

    payload = request.get_json(silent=True) or {}
    url = (payload.get("url") or "").strip()
    preset = payload.get("preset", "best_mp4")
    vpn_id = str(payload.get("vpn") or "").strip()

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
        executor.submit(run_download_job, job_id, url, preset, vpn_id)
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
