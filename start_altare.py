"""
Altare コンテナ向け起動スクリプト (wireproxy + Gunicorn)

Proton VPN の WireGuard .conf を使ってユーザー空間で SOCKS5 プロキシ (127.0.0.1:1080) を起動し、
そのまま Gunicorn (web:app) を立ち上げます。

使い方 (以下のどちらか):
  1. Altare の Files 画面から、同じフォルダに `proton.conf` を直接アップロードする (GitHub には上げない)
  2. Altare の環境変数 `WIREPROXY_CONF` に `.conf` ファイルの中身を貼り付ける

Altare の起動コマンド (Startup Command):
    /home/container/.venv/bin/python start_altare.py
"""

import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import time
import urllib.request

BASE_DIR = Path(__file__).resolve().parent
WIREPROXY_BIN = BASE_DIR / "wireproxy"
WG_CONF_PATH = BASE_DIR / "proton.conf"
RUNTIME_CONF_PATH = Path("/tmp/wireproxy.conf")


def ensure_wireproxy() -> Path:
    if WIREPROXY_BIN.exists():
        return WIREPROXY_BIN

    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64"):
        arch = "arm64"
    else:
        arch = "amd64"

    url = f"https://github.com/windtf/wireproxy/releases/latest/download/wireproxy_linux_{arch}.tar.gz"
    archive_path = Path("/tmp/wireproxy.tar.gz")
    print(f"[boot] downloading wireproxy ({arch}) from {url}", flush=True)
    urllib.request.urlretrieve(url, archive_path)

    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if member.name.endswith("wireproxy") and member.isfile():
                src = tf.extractfile(member)
                if src is None:
                    continue
                WIREPROXY_BIN.write_bytes(src.read())
                break

    archive_path.unlink(missing_ok=True)
    if not WIREPROXY_BIN.exists():
        raise RuntimeError("wireproxy binary not found inside downloaded archive")
    WIREPROXY_BIN.chmod(0o755)
    print("[boot] wireproxy installed", flush=True)
    return WIREPROXY_BIN


def load_wg_config() -> str:
    env_conf = os.environ.get("WIREPROXY_CONF", "").strip()
    if env_conf:
        return env_conf
    if WG_CONF_PATH.exists():
        return WG_CONF_PATH.read_text(encoding="utf-8")
    raise RuntimeError(
        "Proton VPN の設定が見つかりません。Altare の Files に proton.conf を置くか、"
        "環境変数 WIREPROXY_CONF を設定してください。"
    )


def main() -> None:
    wg_conf = load_wg_config().strip()
    if "[Socks5]" not in wg_conf:
        wg_conf = f"{wg_conf}\n\n[Socks5]\nBindAddress = 127.0.0.1:1080\n"
    RUNTIME_CONF_PATH.write_text(wg_conf, encoding="utf-8")

    bin_path = ensure_wireproxy()
    print("[boot] starting wireproxy on socks5h://127.0.0.1:1080", flush=True)
    subprocess.Popen([str(bin_path), "-c", str(RUNTIME_CONF_PATH)])
    time.sleep(1.5)

    os.environ.setdefault("YTDLP_PROXY", "socks5h://127.0.0.1:1080")
    port = os.environ.get("PORT", "5000")
    app_target = os.environ.get("GUNICORN_APP", "web:app")

    cmd = [
        sys.executable,
        "-m",
        "gunicorn",
        app_target,
        "--threads",
        "8",
        "--bind",
        f"0.0.0.0:{port}",
    ]
    print(f"[boot] exec: {' '.join(cmd)}", flush=True)
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()