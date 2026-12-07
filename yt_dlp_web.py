import atexit
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import gc
import ipaddress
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
from urllib.parse import urlparse
import urllib.request
import uuid

from flask import Flask, jsonify, make_response, render_template, request, send_file
import requests
import yt_dlp

BASE_DIR = Path(__file__).resolve().parent
app = Flask(__name__, template_folder=str(BASE_DIR))

# 環境変数設定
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

MAX_FILESIZE_MB = int(os.environ.get("MAX_FILESIZE_MB", "500"))
RATE_LIMIT_PER_MIN = int(os.environ.get("RATE_LIMIT_PER_MIN", "15"))
YTDLP_PROXY = os.environ.get("YTDLP_PROXY", "").strip(" \"'")
YTDLP_PROXY_DOMAINS = (
    os.environ.get("YTDLP_PROXY_DOMAINS", "").strip(" \"'") or "tver.jp"
)

_wireproxy_proc: subprocess.Popen | None = None
_wireproxy_error: str = ""


def start_wireproxy_if_configured() -> None:
    """proton.conf または WIREPROXY_CONF がある場合、user-space の wireproxy を自動起動する"""
    global YTDLP_PROXY, _wireproxy_proc, _wireproxy_error

    def normalize_wg_conf(raw: str) -> str:
        val = raw.replace("\\n", "\n").strip()
        if "\n" in val:
            lines = [ln.strip() for ln in val.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            return "\n".join(lines)
        idx = val.find("[Interface]")
        if idx != -1:
            val = val[idx:]
        for token in (
            "[Interface]", "[Peer]", "[Socks5]",
            "PrivateKey", "Address", "DNS", "MTU",
            "PublicKey", "AllowedIPs", "Endpoint",
            "PersistentKeepalive", "PresharedKey", "BindAddress",
        ):
            val = re.sub(rf"\s+(?={re.escape(token)}(?:\s*=|\s|$))", "\n", val)
        lines = [ln.strip() for ln in val.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        return "\n".join(lines)

    env_conf = os.environ.get("WIREPROXY_CONF", "").strip()
    file_conf_path = BASE_DIR / "proton.conf"
    if env_conf:
        wg_conf = normalize_wg_conf(env_conf)
    elif file_conf_path.exists():
        wg_conf = file_conf_path.read_text(encoding="utf-8").strip()
    else:
        _wireproxy_error = "WIREPROXY_CONF も proton.conf も見つかりません"
        return

    if "[Socks5]" not in wg_conf:
        wg_conf = f"{wg_conf}\n\n[Socks5]\nBindAddress = 127.0.0.1:1080\n"

    runtime_conf = Path("/tmp/wireproxy.conf")
    runtime_conf.write_text(wg_conf, encoding="utf-8")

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

    print("[boot] starting wireproxy on socks5h://127.0.0.1:1080", flush=True)
    _wireproxy_proc = subprocess.Popen([str(wireproxy_bin), "-c", str(runtime_conf)])
    atexit.register(lambda: _wireproxy_proc.terminate() if _wireproxy_proc else None)
    time.sleep(1.5)
    if _wireproxy_proc.poll() is not None:
        out = _wireproxy_proc.stdout.read()[:300] if _wireproxy_proc.stdout else ""
        keys_found = [ln.split("=")[0].strip() for ln in wg_conf.splitlines() if "=" in ln or ln.startswith("[")]
        _wireproxy_error = f"wireproxy exited ({_wireproxy_proc.returncode}): {out} | keys={keys_found}"
        return

    if not YTDLP_PROXY:
        YTDLP_PROXY = "socks5h://127.0.0.1:1080"


try:
    start_wireproxy_if_configured()
except Exception as boot_exc:
    _wireproxy_error = str(boot_exc)
    print(f"[boot] wireproxy init failed: {boot_exc}", flush=True)

# 同時実行は必ず1ジョブに制限
executor = ThreadPoolExecutor(max_workers=1)
jobs_lock = threading.Lock()
rate_lock = threading.Lock()
process_lock = threading.Lock()
is_busy = False

# 匿名アップロード時に一貫して使うビジタートークン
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
    status: str = "queued"  # queued | downloading | processing | uploading | done | cancelled | error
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
    """Content-Length を維持したままアップロード進捗を計測するためのファイルラッパー"""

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
    """マルチパートチャンク用の進捗計測ラッパー"""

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
    """SSRF対策: http/https かつ パブリックIPに解決されるURLのみ許可する"""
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


def apply_proxy_if_needed(ydl_opts: dict, url: str) -> None:
    """YTDLP_PROXY が設定されている場合、対象ドメイン（デフォルト tver.jp）にプロキシを適用する"""
    if not YTDLP_PROXY:
        return
    if YTDLP_PROXY_DOMAINS == "*":
        ydl_opts["proxy"] = YTDLP_PROXY
        return

    host = (urlparse(url).hostname or "").lower()
    domains = [d.strip().lower() for d in YTDLP_PROXY_DOMAINS.split(",") if d.strip()]
    if any(host == d or host.endswith(f".{d}") for d in domains):
        ydl_opts["proxy"] = YTDLP_PROXY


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
) -> dict:
    """
    storage.to REST API (init -> PUT -> confirm -> expiry) でファイルをアップロードする。
    50MB超のファイルは自動的にマルチパートアップロードを実行する。
    """
    file_size = file_path.stat().st_size
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    tag = job_id[:8]
    print(f"[{tag}] storage.to init: {filename} ({file_size} bytes)", flush=True)

    # 1. /upload/init
    init_resp = requests.post(
        f"{STORAGE_TO_BASE}/upload/init",
        headers=storage_to_headers(),
        json={
            "filename": filename[:255],
            "content_type": content_type,
            "size": file_size,
        },
        timeout=(15, 30),
    )
    init_data = safe_json(init_resp)
    if not init_resp.ok or not init_data.get("success"):
        raise RuntimeError(init_data.get("error", f"storage.to init failed ({init_resp.status_code})"))

    r2_key = init_data["r2_key"]
    owner_token = init_data.get("owner_token", "")
    upload_type = init_data.get("type", "single")
    print(f"[{tag}] storage.to type={upload_type}", flush=True)

    uploaded_bytes = 0
    start_time = time.time()

    def on_bytes_sent(n: int) -> None:
        nonlocal uploaded_bytes
        uploaded_bytes += n
        elapsed = max(0.1, time.time() - start_time)
        mb_per_s = (uploaded_bytes / (1024 * 1024)) / elapsed
        pct = round((uploaded_bytes / max(1, file_size)) * 100, 1)
        with jobs_lock:
            j = JOBS.get(job_id)
            if j:
                if j.cancelled:
                    raise DownloadCancelled("ユーザーによりキャンセルされました。")
                j.progress = min(99.5, pct)
                j.speed = f"{mb_per_s:.2f} MB/s"

    # 2. PUT bytes to presigned URL(s)
    if upload_type == "single":
        upload_url = init_data["upload_url"]
        with file_path.open("rb") as f:
            reader = ProgressFileReader(f, file_size, on_bytes_sent)
            put_resp = requests.put(
                upload_url,
                data=reader,
                headers={"Content-Type": content_type},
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
                timeout=(15, 30),
            )
            parts_data = safe_json(parts_resp)
            if not parts_resp.ok or not parts_data.get("success"):
                raise RuntimeError(parts_data.get("error", "storage.to /upload/parts failed"))
            for item in parts_data.get("part_urls", []):
                part_urls[int(item["partNumber"])] = item["url"]

        uploaded_parts: list[dict] = []
        try:
            with file_path.open("rb") as f:
                for part_num in range(1, total_parts + 1):
                    chunk = f.read(part_size)
                    print(f"[{tag}] uploading part {part_num}/{total_parts}", flush=True)
                    reader = ProgressBytesReader(chunk, on_bytes_sent)
                    put_resp = requests.put(
                        part_urls[part_num],
                        data=reader,
                        timeout=(15, 180),
                    )
                    del chunk, reader
                    if not put_resp.ok:
                        raise RuntimeError(f"Part {part_num} PUT failed ({put_resp.status_code})")
                    etag = put_resp.headers.get("ETag", "")
                    uploaded_parts.append({"partNumber": part_num, "etag": etag})

            comp_resp = requests.post(
                f"{STORAGE_TO_BASE}/upload/complete-multipart",
                headers=storage_to_headers(owner_token),
                json={"upload_id": upload_id, "parts": uploaded_parts},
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
                    timeout=10,
                )
            except Exception:
                pass
            raise
    else:
        raise RuntimeError(f"未対応のアップロード方式です: {upload_type}")

    # 3. /upload/confirm
    print(f"[{tag}] storage.to confirm", flush=True)
    confirm_resp = requests.post(
        f"{STORAGE_TO_BASE}/upload/confirm",
        headers=storage_to_headers(owner_token),
        json={
            "filename": filename[:255],
            "size": file_size,
            "content_type": content_type,
            "r2_key": r2_key,
        },
        timeout=(15, 30),
    )
    confirm_data = safe_json(confirm_resp)
    if not confirm_resp.ok or not confirm_data.get("success"):
        raise RuntimeError(confirm_data.get("error", "storage.to confirm failed"))

    file_info = confirm_data["file"]
    file_id = file_info["id"]
    confirm_owner_token = confirm_data.get("owner_token") or owner_token

    # 4. 有効期限を 7 日に設定 (/file/{id}/expiry)
    print(f"[{tag}] storage.to set expiry={expiry_days}d for {file_id}", flush=True)
    expiry_resp = requests.post(
        f"{STORAGE_TO_BASE}/file/{file_id}/expiry",
        headers=storage_to_headers(confirm_owner_token),
        json={"days": expiry_days},
        timeout=(15, 30),
    )
    if expiry_resp.ok:
        exp_data = safe_json(expiry_resp)
        if exp_data.get("file", {}).get("expires_at"):
            file_info["expires_at"] = exp_data["file"]["expires_at"]

    print(f"[{tag}] storage.to done: {file_info.get('url')}", flush=True)
    return file_info


def run_download_job(job_id: str, url: str, preset: str) -> None:
    global is_busy
    tag = job_id[:8]

    with jobs_lock:
        job = JOBS[job_id]
        job.status = "downloading"

    def progress_hook(d: dict) -> None:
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
            elif st == "finished":
                j.status = "processing"
                j.progress = 99.0

    outtmpl = str(DOWNLOAD_DIR / f"{job_id}_%(id)s.%(ext)s")
    ydl_opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "outtmpl": outtmpl,
        "max_filesize": MAX_FILESIZE_MB * 1024 * 1024,
        "progress_hooks": [progress_hook],
    }
    apply_proxy_if_needed(ydl_opts, url)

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
        print(
            f"[{tag}] yt-dlp start: {url} ({preset}) proxy_applied={bool(ydl_opts.get('proxy'))} domains={YTDLP_PROXY_DOMAINS}",
            flush=True,
        )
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

        uploaded = upload_to_storage_to(
            job_id,
            target_path,
            clean_name,
            expiry_days=STORAGE_TO_EXPIRY_DAYS,
        )

        with jobs_lock:
            job.status = "done"
            job.progress = 100.0
            job.speed = ""
            job.share_url = uploaded.get("url", "")
            job.expires_at = uploaded.get("expires_at", "")
            job.human_size = uploaded.get("human_size", "")
    except DownloadCancelled:
        print(f"[{tag}] cancelled by user", flush=True)
        with jobs_lock:
            job.status = "cancelled"
            job.error = "キャンセルされました。"
    except Exception as exc:
        print(f"[{tag}] error: {exc}", flush=True)
        with jobs_lock:
            job.status = "error"
            job.error = f"処理に失敗しました: {exc}"
    finally:
        # 1. ローカルの一時ファイルを完全に削除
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

        # 2. 参照を破棄し、ガベージコレクションでメモリを解放
        del info, uploaded, target_path
        with jobs_lock:
            old_ids = [jid for jid in JOBS if jid != job_id]
            for jid in old_ids:
                JOBS.pop(jid, None)
        gc.collect()

        # 3. メモリ解放が終わってから次のユーザーのリクエストを受け付ける
        with process_lock:
            is_busy = False
        print(f"[{tag}] cleanup complete, ready for next request", flush=True)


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


@app.get("/healthz")
def healthz():
    with process_lock:
        busy = is_busy
    wp_alive = bool(_wireproxy_proc and _wireproxy_proc.poll() is None)
    wp_err = _wireproxy_error
    if _wireproxy_proc and _wireproxy_proc.poll() is not None and not wp_err:
        wp_err = f"wireproxy exited ({_wireproxy_proc.returncode})"
    return jsonify({
        "status": "ok",
        "busy": busy,
        "wireproxy": wp_alive,
        "wireproxy_error": wp_err,
        "proxy_domains": YTDLP_PROXY_DOMAINS,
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
    ok, err = is_safe_public_url(url)
    if not ok:
        return jsonify({"error": err}), 400

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 30,
    }
    apply_proxy_if_needed(ydl_opts, url)
    print(f"[info] url={url} proxy_applied={bool(ydl_opts.get('proxy'))} domains={YTDLP_PROXY_DOMAINS}", flush=True)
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
        executor.submit(run_download_job, job_id, url, preset)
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
