<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>yt-dlp オンライン動画ダウンローダー</title>
  <link rel="icon" type="image/svg+xml" href="./favicon.svg?v=3" />
  <style>
    :root {
      --bg: #050a14;
      --surface: rgba(15, 23, 42, 0.78);
      --surface-solid: #0f172a;
      --surface-2: rgba(2, 6, 23, 0.65);
      --text: #f8fafc;
      --text-soft: #cbd5e1;
      --muted: #94a3b8;
      --border: rgba(148, 163, 184, 0.18);
      --border-strong: rgba(148, 163, 184, 0.3);
      --primary: #3b82f6;
      --primary-2: #06b6d4;
      --primary-hover: #2563eb;
      --success: #10b981;
      --error: #ef4444;
      --radius: 20px;
      --radius-sm: 12px;
      color-scheme: dark;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Hiragino Sans", "Noto Sans JP", sans-serif;
      background:
        radial-gradient(900px 480px at 15% -10%, rgba(59, 130, 246, 0.22), transparent 60%),
        radial-gradient(760px 440px at 90% 5%, rgba(6, 182, 212, 0.16), transparent 60%),
        radial-gradient(640px 420px at 50% 100%, rgba(16, 185, 129, 0.10), transparent 60%),
        var(--bg);
      color: var(--text);
      line-height: 1.6;
      padding: 2.75rem 1rem 3.5rem;
    }
    .container { max-width: 820px; margin: 0 auto; }

    .hero {
      text-align: center;
      margin-bottom: 1.4rem;
    }
    .header-badge {
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      font-size: 0.74rem;
      font-weight: 600;
      letter-spacing: 0.04em;
      color: #bae6fd;
      background: rgba(14, 165, 233, 0.12);
      border: 1px solid rgba(56, 189, 248, 0.28);
      padding: 0.28rem 0.8rem;
      border-radius: 999px;
      margin-bottom: 0.85rem;
    }
    .header-badge .dot {
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: #38bdf8;
      box-shadow: 0 0 10px #38bdf8;
    }
    h1 {
      margin: 0 0 0.45rem;
      font-size: clamp(1.65rem, 4vw, 2.2rem);
      font-weight: 800;
      letter-spacing: -0.02em;
      background: linear-gradient(120deg, #f8fafc 20%, #93c5fd 65%, #5eead4 100%);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
    }
    .subtitle {
      margin: 0 auto;
      max-width: 560px;
      color: var(--muted);
      font-size: 0.93rem;
    }

    .card {
      background: var(--surface);
      backdrop-filter: blur(18px);
      -webkit-backdrop-filter: blur(18px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 1.75rem;
      box-shadow:
        0 24px 60px rgba(0, 0, 0, 0.45),
        inset 0 1px 0 rgba(255, 255, 255, 0.06);
    }

    #vpn-row {
      display: none;
      margin-bottom: 1rem;
      padding: 0.6rem 0.85rem;
      border-radius: var(--radius-sm);
      background: var(--surface-2);
      border: 1px solid var(--border);
      align-items: center;
      gap: 0.6rem;
      flex-wrap: wrap;
    }
    #vpn-row label {
      font-size: 0.82rem;
      font-weight: 600;
      color: var(--text-soft);
    }
    #vpn-badge {
      font-size: 0.78rem;
      font-weight: 600;
      padding: 0.25rem 0.7rem;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: rgba(15, 23, 42, 0.85);
    }
    #vpn-refresh-btn {
      margin-left: auto;
      padding: 0.42rem 0.85rem;
      font-size: 0.78rem;
      background: rgba(51, 65, 85, 0.75);
      border: 1px solid var(--border);
    }
    #vpn-refresh-btn:hover:not(:disabled) { background: rgba(71, 85, 105, 0.9); }

    .input-row {
      display: flex;
      gap: 0.65rem;
      flex-wrap: wrap;
    }
    input[type="url"],
    input[type="text"],
    select {
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      background: var(--surface-2);
      color: var(--text);
      outline: none;
      transition: border-color 0.15s ease, box-shadow 0.15s ease, background 0.15s ease;
    }
    input[type="url"] {
      flex: 1 1 360px;
      padding: 0.88rem 1.05rem;
      font-size: 0.95rem;
    }
    input[type="url"]::placeholder,
    input[type="text"]::placeholder {
      color: #64748b;
    }
    input[type="url"]:focus,
    input[type="text"]:focus,
    select:focus {
      border-color: #38bdf8;
      box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.18);
    }
    select {
      padding: 0.68rem 0.9rem;
      font-size: 0.9rem;
      cursor: pointer;
    }

    button {
      padding: 0.85rem 1.45rem;
      border: 1px solid rgba(255, 255, 255, 0.08);
      border-radius: var(--radius-sm);
      font-size: 0.93rem;
      font-weight: 600;
      cursor: pointer;
      background: linear-gradient(135deg, var(--primary), #2563eb);
      color: #fff;
      box-shadow: 0 6px 20px rgba(37, 99, 235, 0.3);
      transition: transform 0.12s ease, filter 0.15s ease, opacity 0.15s ease;
    }
    button:hover:not(:disabled) {
      filter: brightness(1.08);
      transform: translateY(-1px);
    }
    button:active:not(:disabled) { transform: translateY(0); }
    button:disabled { opacity: 0.5; cursor: not-allowed; box-shadow: none; }

    .status {
      margin-top: 1rem;
      padding: 0.85rem 1rem;
      border-radius: var(--radius-sm);
      font-size: 0.9rem;
      display: none;
      border: 1px solid transparent;
    }
    .status.info { display: block; background: rgba(59, 130, 246, 0.12); border-color: rgba(59, 130, 246, 0.32); color: #bfdbfe; }
    .status.error { display: block; background: rgba(239, 68, 68, 0.12); border-color: rgba(239, 68, 68, 0.35); color: #fecaca; }
    .status.success { display: block; background: rgba(16, 185, 129, 0.12); border-color: rgba(16, 185, 129, 0.35); color: #a7f3d0; }

    .share-box {
      margin-top: 1rem;
      padding: 1.05rem 1.15rem;
      border-radius: var(--radius-sm);
      background: rgba(16, 185, 129, 0.08);
      border: 1px solid rgba(16, 185, 129, 0.38);
      display: none;
    }
    .share-link-row {
      display: flex;
      gap: 0.65rem;
      flex-wrap: wrap;
      align-items: center;
      margin-top: 0.55rem;
    }
    .share-expiry {
      display: none;
      margin-top: 0.65rem;
      padding: 0.42rem 0.72rem;
      border-radius: 8px;
      background: rgba(15, 23, 42, 0.48);
      border: 1px solid rgba(16, 185, 129, 0.25);
      color: #e2e8f0;
      font-size: 0.84rem;
      line-height: 1.45;
    }
    .share-expiry strong {
      color: #6ee7b7;
      font-weight: 600;
    }
    .share-expiry .expiry-rel {
      color: #cbd5e1;
      margin-left: 0.35rem;
    }
    .history-box {
      display: none;
      margin-top: 1.15rem;
      padding: 0.95rem 1.05rem;
      border-radius: var(--radius-sm);
      background: rgba(15, 23, 42, 0.42);
      border: 1px solid rgba(148, 163, 184, 0.22);
    }
    .history-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem;
      margin-bottom: 0.65rem;
    }
    .history-title {
      font-size: 0.85rem;
      font-weight: 700;
      color: #cbd5e1;
    }
    .btn-mini {
      padding: 0.28rem 0.6rem;
      font-size: 0.76rem;
      border-radius: 6px;
      border: 1px solid rgba(148, 163, 184, 0.3);
      background: rgba(30, 41, 59, 0.75);
      color: #e2e8f0;
      cursor: pointer;
      white-space: nowrap;
    }
    .btn-mini:hover {
      background: rgba(51, 65, 85, 0.9);
    }
    .btn-mini-danger {
      border-color: rgba(248, 113, 113, 0.35);
      color: #fca5a5;
    }
    .history-list {
      display: flex;
      flex-direction: column;
      gap: 0.55rem;
    }
    .history-item {
      padding: 0.65rem 0.78rem;
      border-radius: 8px;
      background: rgba(30, 41, 59, 0.48);
      border: 1px solid rgba(148, 163, 184, 0.16);
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
    }
    .history-item.is-expired {
      opacity: 0.62;
    }
    .history-item-body {
      display: flex;
      gap: 0.65rem;
      align-items: flex-start;
    }
    .history-thumb {
      width: 84px;
      height: 48px;
      object-fit: cover;
      border-radius: 6px;
      flex-shrink: 0;
      background: rgba(15, 23, 42, 0.7);
      border: 1px solid rgba(148, 163, 184, 0.2);
    }
    .history-item-main {
      flex: 1 1 auto;
      min-width: 0;
      display: flex;
      flex-direction: column;
      gap: 0.28rem;
    }
    .history-meta {
      font-size: 0.76rem;
      color: #94a3b8;
    }
    .history-item-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem;
      flex-wrap: wrap;
    }
    .history-name {
      font-size: 0.84rem;
      font-weight: 600;
      color: #f1f5f9;
      word-break: break-word;
    }
    .history-expiry {
      font-size: 0.76rem;
      color: #94a3b8;
    }
    .history-expiry.is-expired {
      color: #fca5a5;
    }
    .history-item-actions {
      display: flex;
      align-items: center;
      gap: 0.45rem;
      flex-wrap: wrap;
    }
    .history-link {
      color: #38bdf8;
      font-size: 0.8rem;
      word-break: break-all;
      flex: 1 1 200px;
      text-decoration: none;
    }
    .history-link:hover {
      text-decoration: underline;
    }
    .share-link {
      color: #38bdf8;
      word-break: break-all;
      font-weight: 600;
      font-size: 0.95rem;
      flex: 1 1 260px;
      text-decoration: none;
    }
    .share-link:hover { text-decoration: underline; }
    .btn-copy {
      padding: 0.52rem 0.95rem;
      font-size: 0.82rem;
      background: rgba(30, 41, 59, 0.9);
      border: 1px solid var(--border-strong);
      box-shadow: none;
    }
    .btn-copy:hover:not(:disabled) { background: rgba(51, 65, 85, 0.95); }

    .progress-wrap {
      margin-top: 1.1rem;
      padding: 0.9rem 1rem;
      border-radius: var(--radius-sm);
      background: var(--surface-2);
      border: 1px solid var(--border);
      display: none;
    }
    .progress-bar-bg {
      width: 100%;
      height: 10px;
      background: rgba(30, 41, 59, 0.8);
      border-radius: 999px;
      overflow: hidden;
    }
    .progress-bar-fill {
      height: 100%;
      width: 0%;
      border-radius: 999px;
      background: linear-gradient(90deg, #3b82f6, #06b6d4, #10b981);
      box-shadow: 0 0 14px rgba(56, 189, 248, 0.45);
      transition: width 0.25s ease;
    }
    .progress-meta {
      margin-top: 0.55rem;
      font-size: 0.82rem;
      color: var(--muted);
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 0.5rem;
      flex-wrap: wrap;
    }

    .preview {
      margin-top: 1.5rem;
      padding-top: 1.5rem;
      border-top: 1px solid var(--border);
      display: none;
    }
    .preview-grid {
      display: grid;
      grid-template-columns: 260px 1fr;
      gap: 1.35rem;
      align-items: start;
    }
    .thumb {
      width: 100%;
      border-radius: var(--radius-sm);
      object-fit: cover;
      background: var(--surface-2);
      aspect-ratio: 16 / 9;
      border: 1px solid var(--border);
      box-shadow: 0 10px 26px rgba(0, 0, 0, 0.35);
    }
    .video-title {
      margin: 0 0 0.35rem;
      font-size: 1.1rem;
      font-weight: 700;
      line-height: 1.4;
      color: #f8fafc;
    }
    .video-meta {
      margin: 0 0 1rem;
      color: var(--muted);
      font-size: 0.84rem;
    }
    .options {
      display: flex;
      gap: 0.65rem;
      flex-wrap: wrap;
      align-items: center;
    }
    .options select#format-select { flex: 1 1 200px; }
    .btn-download {
      background: linear-gradient(135deg, #10b981, #059669);
      box-shadow: 0 6px 20px rgba(16, 185, 129, 0.28);
    }
    .btn-cancel {
      background: rgba(220, 38, 38, 0.9);
      padding: 0.4rem 0.85rem;
      font-size: 0.78rem;
      box-shadow: none;
    }

    .trim-box {
      margin-top: 0.95rem;
      padding: 0.85rem 0.95rem;
      border-radius: var(--radius-sm);
      background: var(--surface-2);
      border: 1px solid var(--border);
    }
    .trim-title {
      font-size: 0.74rem;
      font-weight: 600;
      letter-spacing: 0.04em;
      color: var(--muted);
      margin-bottom: 0.55rem;
    }
    .trim-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 0.6rem;
    }
    .trim-field {
      display: flex;
      flex-direction: column;
      gap: 0.25rem;
      font-size: 0.75rem;
      color: var(--text-soft);
    }
    .trim-field input[type="text"],
    .trim-field select {
      width: 100%;
      padding: 0.5rem 0.65rem;
      font-size: 0.84rem;
    }


    .changelog-card {
      margin-top: 1.25rem;
      background: var(--surface);
      backdrop-filter: blur(18px);
      -webkit-backdrop-filter: blur(18px);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 1.25rem 1.5rem;
      box-shadow: 0 16px 40px rgba(0, 0, 0, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.05);
    }
    .changelog-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
      margin-bottom: 0.85rem;
    }
    .changelog-header h2 {
      margin: 0;
      font-size: 0.96rem;
      font-weight: 700;
      color: #e2e8f0;
    }
    .ver-pill {
      font-size: 0.72rem;
      font-weight: 700;
      color: #7dd3fc;
      background: rgba(56, 189, 248, 0.12);
      border: 1px solid rgba(56, 189, 248, 0.28);
      padding: 0.18rem 0.6rem;
      border-radius: 999px;
      white-space: nowrap;
    }
    .changelog-list {
      list-style: none;
      margin: 0;
      padding: 0;
      display: grid;
      gap: 0.6rem;
    }
    .changelog-item {
      display: grid;
      grid-template-columns: 112px 1fr;
      gap: 0.75rem;
      align-items: start;
      padding: 0.6rem 0.75rem;
      border-radius: 10px;
      background: var(--surface-2);
      border: 1px solid rgba(148, 163, 184, 0.12);
      font-size: 0.83rem;
    }
    .changelog-ver {
      font-weight: 700;
      color: #bae6fd;
      font-variant-numeric: tabular-nums;
      line-height: 1.4;
    }
    .changelog-date {
      display: block;
      font-size: 0.7rem;
      font-weight: 400;
      color: var(--muted);
    }
    .changelog-desc {
      color: var(--text-soft);
      line-height: 1.5;
    }
    @media (max-width: 560px) {
      .changelog-item { grid-template-columns: 1fr; gap: 0.2rem; }
    }

    .footer-note {
      margin-top: 1.5rem;
      text-align: center;
      color: var(--muted);
      font-size: 0.78rem;
      line-height: 1.8;
    }
    .footer-note a {
      color: #7dd3fc;
      text-decoration: none;
      border-bottom: 1px solid rgba(125, 211, 252, 0.35);
      padding-bottom: 1px;
    }
    .footer-note a:hover { color: #bae6fd; border-bottom-color: #bae6fd; }

    @media (max-width: 660px) {
      body { padding: 1.5rem 0.85rem 2.5rem; }
      .card { padding: 1.25rem; border-radius: 16px; }
      .preview-grid { grid-template-columns: 1fr; }
      .trim-grid { grid-template-columns: 1fr 1fr; }
      #vpn-refresh-btn { margin-left: 0; }
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="hero">
      <span class="header-badge"><span class="dot"></span>yt-dlp + storage.to</span>
      <h1>動画ダウンローダー</h1>
      <p class="subtitle">URLを入力して動画を取得し、storage.to にアップロードして共有リンク（{{ expiry_days }}日間有効）を発行します。</p>
    </div>

    <div class="card">
      <div id="vpn-row" style="display: none;">
        <label for="vpn-select">接続地域 (VPN)</label>
        <select id="vpn-select"></select>
        <span id="vpn-badge"></span>
        <button id="vpn-refresh-btn" type="button">速度更新</button>
      </div>

      <form id="info-form" class="input-row">
        <input id="video-url" type="url" placeholder="https://www.youtube.com/watch?v=..." required />
        <button id="fetch-btn" type="submit">情報を取得</button>
      </form>

      <div id="status" class="status"></div>

      <div id="share-box" class="share-box">
        <div id="share-meta" style="font-size: 0.86rem; color: #a7f3d0; font-weight: 600;"></div>
        <div class="share-link-row">
          <a id="share-link" class="share-link" href="#" target="_blank" rel="noopener noreferrer"></a>
          <button id="copy-btn" class="btn-copy" type="button">URLをコピー</button>
        </div>
        <div id="share-expiry" class="share-expiry"></div>
      </div>

      <div id="progress-wrap" class="progress-wrap">
        <div class="progress-bar-bg">
          <div id="progress-fill" class="progress-bar-fill"></div>
        </div>
        <div class="progress-meta">
          <span id="progress-label">待機中...</span>
          <span style="display: flex; align-items: center; gap: 0.65rem;">
            <span id="progress-stats"></span>
            <button id="cancel-btn" class="btn-cancel" type="button">キャンセル</button>
          </span>
        </div>
      </div>

      <div id="preview" class="preview">
        <div class="preview-grid">
          <img id="thumb" class="thumb" alt="サムネイル" />
          <div>
            <h2 id="video-title" class="video-title"></h2>
            <p id="video-meta" class="video-meta"></p>
            <div class="options">
              <select id="format-select">
                <option value="best_webm" selected>最高画質 (可能なら WEBM)</option>
                <option value="best_mp4">最高画質 (MP4)</option>
                <option value="1080p">フルHD (1080p以下 MP4)</option>
                <option value="720p">標準画質 (720p以下 MP4)</option>
                <option value="audio_mp3">音声のみ (MP3 192kbps)</option>
                <option value="audio_m4a">音声のみ (M4A)</option>
              </select>
              <button id="download-btn" class="btn-download" type="button">取得してアップロード</button>
            </div>
            <div class="trim-box">
              <div class="trim-title">区間切り抜き（任意・空欄で全体取得）</div>
              <div class="trim-grid">
                <label class="trim-field">開始
                  <input id="trim-start" type="text" placeholder="00:30" />
                </label>
                <label class="trim-field">終了
                  <input id="trim-end" type="text" placeholder="01:45" />
                </label>
                <label class="trim-field">形式
                  <select id="trim-format">
                    <option value="webm">WEBM</option>
                    <option value="mp4">MP4</option>
                  </select>
                </label>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div id="history-box" class="history-box">
        <div class="history-header">
          <span class="history-title">最近の共有リンク（このブラウザのみ保存）</span>
          <button id="history-clear-btn" class="btn-mini btn-mini-danger" type="button">履歴を消す</button>
        </div>
        <div id="history-list" class="history-list"></div>
      </div>
    </div>

    <div class="changelog-card">
      <div class="changelog-header">
        <h2>変更履歴{% if is_admin %} <span style="font-size:0.72rem;font-weight:600;color:#fbbf24;margin-left:6px;">管理者表示</span>{% endif %}</h2>
        <span class="ver-pill">version. 2.3.0</span>
      </div>
      {% if is_admin %}
      <ul class="changelog-list">
        <li class="changelog-item">
          <div class="changelog-ver">version. 2.3.0<span class="changelog-date">2027-01-01</span></div>
          <div class="changelog-desc">Altare 規約対応で wireproxy / VPN・プロキシ機能を完全撤去（直接接続専用化）・エラー要約/配信終了判定・ANSI 除去・有効期限の端末時刻表示・localStorage 自動復帰と履歴・YTDLP_BUFFER_KB/YTDLP_HTTP_CHUNK_MB 対応</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 2.2.0<span class="changelog-date">2026-12-30</span></div>
          <div class="changelog-desc">UIデザイン刷新・利用規約ページ（/terms）公開・.mkv の .mp4 自動変換統一</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 2.1.0<span class="changelog-date">2026-12-29</span></div>
          <div class="changelog-desc">区間切り抜き（MP4 / WEBM）追加・WEBM 優先プリセット（best_webm）・FFMPEG_THREADS 対応</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 2.0.0<span class="changelog-date">2026-12-18〜19</span></div>
          <div class="changelog-desc">storage.to 並列マルチパートアップロード &amp; リトライ強化・低速自動キャンセル・VPN「なし（直接接続）」・スロット100拡張・MX/CA対応・アップロード VPN 設定（current/auto/slot/custom）</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.10.0<span class="changelog-date">2026-12-16〜17</span></div>
          <div class="changelog-desc">.env 自動読み込み対応・アップロード VPN「auto」モード追加・VPN バッジ表示改善・Ping 計測リトライ/タイムアウト強化</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.9.0<span class="changelog-date">2026-12-13〜14</span></div>
          <div class="changelog-desc">管理画面（/admin）とセッション管理を導入・VPN 候補選択ロジックを刷新</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.8.0<span class="changelog-date">2026-12-11</span></div>
          <div class="changelog-desc">VPN 選択 UI とエラーハンドリングを改善・共有リンク管理の注記を追加</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.7.0<span class="changelog-date">2026-12-09</span></div>
          <div class="changelog-desc">wireproxy / VPN 管理を刷新・全サーバー一括速度チェック・ステータスキャッシュ・DNS / MTU / IPv6 接続修正</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.6.0<span class="changelog-date">2026-12-08</span></div>
          <div class="changelog-desc">ジョブのキャンセル機能を追加・ダウンロード回数制限（STORAGE_MAX_DOWNLOADS / 自動削除）に対応・/healthz 整理</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.5.0<span class="changelog-date">2026-12-06</span></div>
          <div class="changelog-desc">起動時の DOWNLOAD_DIR 自動削除・favicon 配信ルート追加・wireproxy 設定処理とヘルスチェック強化</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.4.0<span class="changelog-date">2026-11-23</span></div>
          <div class="changelog-desc">yt_dlp_web.py / main.py 構成へ統合・プロキシ対応・CORS 設定整理</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.3.0<span class="changelog-date">2026-11-22</span></div>
          <div class="changelog-desc">Video Web Downloader へ移行・API トークン環境変数整理・アップロード進捗表示・エラー文改善</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.2.0<span class="changelog-date">2026-11-21</span></div>
          <div class="changelog-desc">storage.to API アップロード先を更新・ffmpeg 導入・history.txt ログ廃止</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.1.0<span class="changelog-date">2026-10-30〜31</span></div>
          <div class="changelog-desc">動画ダウンロード・アップロード機能の基礎を実装（GitHub Actions 連携・JSON 応答）</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.0.0<span class="changelog-date">2026-10-27</span></div>
          <div class="changelog-desc">初回公開（yt-dlp オンライン動画ダウンローダー）</div>
        </li>
      </ul>
      {% else %}
      <ul class="changelog-list">
        <li class="changelog-item">
          <div class="changelog-ver">version. 2.3.0<span class="changelog-date">2027-01-01</span></div>
          <div class="changelog-desc">接続地域（VPN）機能を削除・エラー表示を改善・有効期限の端末時刻表示・進行中ジョブの自動復帰と共有リンク履歴を追加</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 2.2.0<span class="changelog-date">2026-12-30</span></div>
          <div class="changelog-desc">デザイン刷新・利用規約ページ（/terms）公開・動画形式を MP4 / WEBM に統一</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 2.1.0<span class="changelog-date">2026-12-29</span></div>
          <div class="changelog-desc">区間切り抜き（MP4 / WEBM）に対応・WEBM 優先選択を追加・変換処理を高速化</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 2.0.0<span class="changelog-date">2026-12-18〜19</span></div>
          <div class="changelog-desc">アップロードの並列化と自動リトライ強化・低速時の自動中断・接続地域に「なし（直接接続）」を追加・対応地域を拡充</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.10.0<span class="changelog-date">2026-12-16〜17</span></div>
          <div class="changelog-desc">アップロード接続の自動選択に対応・接続速度バッジ表示と計測の安定性を改善</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.9.0<span class="changelog-date">2026-12-13〜14</span></div>
          <div class="changelog-desc">管理機能とセキュリティを強化・接続先選択ロジックを改善</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.8.0<span class="changelog-date">2026-12-11</span></div>
          <div class="changelog-desc">接続地域選択の操作性とエラー表示を改善・共有リンク管理の案内を追加</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.7.0<span class="changelog-date">2026-12-09</span></div>
          <div class="changelog-desc">接続管理を刷新・一括速度チェックとキャッシュを追加・接続安定性を改善</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.6.0<span class="changelog-date">2026-12-08</span></div>
          <div class="changelog-desc">ジョブのキャンセル機能を追加・ダウンロード回数上限と自動削除に対応</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.5.0<span class="changelog-date">2026-12-06</span></div>
          <div class="changelog-desc">不要な一時ファイルの自動削除に対応・アイコン表示を追加・接続安定性を強化</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.4.0<span class="changelog-date">2026-11-23</span></div>
          <div class="changelog-desc">内部構成を統合・プロキシ対応と通信設定を整理</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.3.0<span class="changelog-date">2026-11-22</span></div>
          <div class="changelog-desc">Web 版へ移行・アップロード進捗表示とエラーメッセージを見直し</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.2.0<span class="changelog-date">2026-11-21</span></div>
          <div class="changelog-desc">アップロード連携を更新・動画変換ツールに対応</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.1.0<span class="changelog-date">2026-10-30〜31</span></div>
          <div class="changelog-desc">動画ダウンロード・共有リンク発行機能の基礎を実装</div>
        </li>
        <li class="changelog-item">
          <div class="changelog-ver">version. 1.0.0<span class="changelog-date">2026-10-27</span></div>
          <div class="changelog-desc">初回公開（オンライン動画ダウンローダー）</div>
        </li>
      </ul>
      {% endif %}
    </div>

    <p class="footer-note">
      最大ファイルサイズ: {{ max_mb }}MB ・ 保存先: storage.to（有効期限 {{ expiry_days }}日）<br />
      発行された共有リンクは管理されており、いつでも削除される場合があります。<br />
      対象サイトの利用規約・著作権法および <a href="/terms">利用規約</a> を遵守してご利用ください。
    </p>
  </div>

  <script>
    const vpnRow = document.getElementById("vpn-row");
    const vpnSelect = document.getElementById("vpn-select");
    const vpnBadge = document.getElementById("vpn-badge");
    const vpnRefreshBtn = document.getElementById("vpn-refresh-btn");
    let vpnListData = [];
    const infoForm = document.getElementById("info-form");
    const urlInput = document.getElementById("video-url");
    const fetchBtn = document.getElementById("fetch-btn");
    const downloadBtn = document.getElementById("download-btn");
    const formatSelect = document.getElementById("format-select");
    const statusEl = document.getElementById("status");
    const shareBox = document.getElementById("share-box");
    const shareMeta = document.getElementById("share-meta");
    const shareExpiry = document.getElementById("share-expiry");

    function formatExpiryInfo(isoStr) {
      if (!isoStr) return null;
      const ms = Date.parse(isoStr);
      if (Number.isNaN(ms)) {
        return { abs: isoStr, rel: "" };
      }
      const d = new Date(ms);
      const parts = Object.fromEntries(
        new Intl.DateTimeFormat("ja-JP", {
          year: "numeric",
          month: "2-digit",
          day: "2-digit",
          weekday: "short",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        }).formatToParts(d).map(p => [p.type, p.value])
      );
      const abs = `${parts.year}/${parts.month}/${parts.day}(${parts.weekday}) ${parts.hour}:${parts.minute} まで`;
      const diffMs = ms - Date.now();
      let rel = "";
      if (diffMs <= 0) {
        rel = "（期限切れ）";
      } else {
        const totalMin = Math.floor(diffMs / 60000);
        const days = Math.floor(totalMin / 1440);
        const hours = Math.floor((totalMin % 1440) / 60);
        const mins = totalMin % 60;
        if (days > 0) {
          rel = `（あと${days}日${hours > 0 ? `${hours}時間` : ""}）`;
        } else if (hours > 0) {
          rel = `（あと${hours}時間${mins > 0 ? `${mins}分` : ""}）`;
        } else if (mins > 0) {
          rel = `（あと${mins}分）`;
        } else {
          rel = "（まもなく終了）";
        }
      }
      return { abs, rel };
    }
    const shareLink = document.getElementById("share-link");
    const copyBtn = document.getElementById("copy-btn");
    const progressWrap = document.getElementById("progress-wrap");
    const progressFill = document.getElementById("progress-fill");
    const progressLabel = document.getElementById("progress-label");
    const progressStats = document.getElementById("progress-stats");
    const cancelBtn = document.getElementById("cancel-btn");
    const previewEl = document.getElementById("preview");
    const thumbEl = document.getElementById("thumb");
    const titleEl = document.getElementById("video-title");
    const metaEl = document.getElementById("video-meta");

    let currentUrl = "";
    let currentVideoInfo = null;

    function renderVpnBadge(info) {
      if (!info) return;
      if (info.status_text === "待機中" || info.status_text === "直接接続 (VPNなし)" || info.id === "none" || info.active === "none") {
        vpnBadge.textContent = `● ${info.status_text || "直接接続 (VPNなし)"}`;
        vpnBadge.style.color = info.color || "#94a3b8";
        vpnBadge.style.borderColor = info.color || "#94a3b8";
        return;
      }
      const pingText = info.ping_ms !== null ? `${info.ping_ms}ms` : "応答なし";
      vpnBadge.textContent = `● ${info.status_text} (${pingText})`;
      vpnBadge.style.color = info.color;
      vpnBadge.style.borderColor = info.color;
    }

    let selectedVpnOverride = "";

    async function switchAndMeasureVpn(vpnId) {
      selectedVpnOverride = vpnId === "none" ? "none" : "";
      vpnSelect.disabled = true;
      vpnRefreshBtn.disabled = true;
      vpnBadge.textContent = "● 接続・計測中...";
      vpnBadge.style.color = "#93c5fd";
      vpnBadge.style.borderColor = "#3b82f6";
      try {
        const res = await fetch("/api/vpns/select", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ vpn: vpnId })
        });
        const data = await parseJsonSafe(res);
        if (!res.ok) throw new Error(data.error || "切替失敗");
        if (data.active && data.active !== vpnId) {
          const opt = vpnSelect.querySelector(`option[value="${vpnId}"]`);
          if (opt) opt.value = data.active;
          vpnSelect.value = data.active;
        }
        renderVpnBadge(data);
        const item = vpnListData.find(v => v.id === vpnId || v.id === data.active);
        if (item) {
          if (data.active) item.id = data.active;
          item.ping_ms = data.ping_ms;
          item.status_text = data.status_text;
          item.color = data.color;
        }
      } catch (err) {
        vpnBadge.textContent = `● ${err.message}`;
        vpnBadge.style.color = "#ef4444";
        vpnBadge.style.borderColor = "#ef4444";
      } finally {
        vpnSelect.disabled = false;
        vpnRefreshBtn.disabled = false;
      }
    }

    async function loadVpns() {
      try {
        vpnRefreshBtn.disabled = true;
        const res = await fetch("/api/vpns");
        const data = await res.json();
        vpnListData = data.vpns || [];
        if (vpnListData.length >= 1) {
          vpnSelect.innerHTML = vpnListData
            .map(v => `<option value="${v.id}">${v.label}</option>`)
            .join("");
          if (selectedVpnOverride === "none" && vpnListData.some(v => v.id === "none")) {
            vpnSelect.value = "none";
          } else if (data.active && vpnListData.some(v => v.id === data.active)) {
            vpnSelect.value = data.active;
          }
          renderVpnBadge(vpnListData.find(v => v.id === vpnSelect.value));
          vpnRow.style.display = "flex";
        }
      } catch (_) {
      } finally {
        vpnRefreshBtn.disabled = false;
      }
    }

    vpnSelect.addEventListener("change", () => switchAndMeasureVpn(vpnSelect.value));
    vpnRefreshBtn.addEventListener("click", () => switchAndMeasureVpn(vpnSelect.value));
    loadVpns();
    let currentJobId = "";
    let pollTimer = null;

    async function parseJsonSafe(res) {
      const text = await res.text();
      try {
        return JSON.parse(text);
      } catch (_) {
        throw new Error(`サーバーエラー (HTTP ${res.status}): しばらく待ってから再試行してください。`);
      }
    }

    function setStatus(msg, type = "info") {
      if (!msg) {
        statusEl.style.display = "none";
        return;
      }
      statusEl.textContent = msg;
      statusEl.className = "status " + type;
    }

    function formatDuration(sec) {
      if (!sec && sec !== 0) return "不明";
      const h = Math.floor(sec / 3600);
      const m = Math.floor((sec % 3600) / 60);
      const s = Math.floor(sec % 60);
      if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
      return `${m}:${String(s).padStart(2, "0")}`;
    }

    cancelBtn.addEventListener("click", async () => {
      if (!currentJobId) return;
      cancelBtn.disabled = true;
      progressLabel.textContent = "キャンセル中...";
      try {
        await fetch(`/api/cancel/${currentJobId}`, { method: "POST" });
      } catch (_) {}
    });

    copyBtn.addEventListener("click", async () => {
      if (!shareLink.href) return;
      await navigator.clipboard.writeText(shareLink.href);
      copyBtn.textContent = "コピーしました";
      setTimeout(() => { copyBtn.textContent = "URLをコピー"; }, 2000);
    });

    infoForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const url = urlInput.value.trim();
      if (!url) return;

      if (pollTimer) clearInterval(pollTimer);
      fetchBtn.disabled = true;
      previewEl.style.display = "none";
      progressWrap.style.display = "none";
      shareBox.style.display = "none";
      setStatus("動画情報を取得しています...", "info");

      try {
        const res = await fetch("/api/info", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url, vpn: vpnSelect.value || "" })
        });
        const data = await parseJsonSafe(res);
        if (!res.ok) throw new Error(data.error || "情報の取得に失敗しました");

        currentUrl = url;
        currentVideoInfo = {
          url,
          title: data.title || "タイトル不明",
          uploader: data.uploader || "不明",
          duration: data.duration ?? null,
          thumbnail: data.thumbnail || "",
        };
        renderPreviewInfo(currentVideoInfo);
        setStatus("");
      } catch (err) {
        setStatus(err.message, "error");
      } finally {
        fetchBtn.disabled = false;
      }
    });

    downloadBtn.addEventListener("click", async () => {
      if (!currentUrl) return;
      if (pollTimer) clearInterval(pollTimer);

      downloadBtn.disabled = true;
      fetchBtn.disabled = true;
      shareBox.style.display = "none";
      progressWrap.style.display = "block";
      progressFill.style.width = "0%";
      progressLabel.textContent = "ジョブを登録中...";
      progressStats.textContent = "";
      setStatus("");

      try {
        const res = await fetch("/api/download", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            url: currentUrl,
            preset: formatSelect.value,
            vpn: vpnSelect.value || "",
            start_time: (document.getElementById("trim-start")?.value || "").trim(),
            end_time: (document.getElementById("trim-end")?.value || "").trim(),
            trim_format: (document.getElementById("trim-format")?.value || "mp4")
          })
        });
        const data = await parseJsonSafe(res);
        if (!res.ok) throw new Error(data.error || "ジョブの作成に失敗しました");

        startJobPolling(data.job_id, false, currentVideoInfo);
      } catch (err) {
        progressWrap.style.display = "none";
        setStatus(err.message, "error");
        downloadBtn.disabled = false;
        fetchBtn.disabled = false;
      }
    });

    const ACTIVE_JOB_KEY = "ytdl_active_job_id";
    const ACTIVE_INFO_KEY = "ytdl_active_job_info";
    const HISTORY_KEY = "ytdl_share_history";
    const HISTORY_LIMIT = 10;
    const historyBox = document.getElementById("history-box");
    const historyList = document.getElementById("history-list");
    const historyClearBtn = document.getElementById("history-clear-btn");

    function renderPreviewInfo(info) {
      if (!info) return;
      if (info.url) currentUrl = info.url;
      thumbEl.src = info.thumbnail || "";
      thumbEl.style.display = info.thumbnail ? "block" : "none";
      titleEl.textContent = info.title || "タイトル不明";
      metaEl.textContent = `投稿者: ${info.uploader || "不明"} / 長さ: ${formatDuration(info.duration)}`;
      previewEl.style.display = "block";
    }

    function saveActiveJobId(id) {
      try {
        if (id) localStorage.setItem(ACTIVE_JOB_KEY, id);
        else localStorage.removeItem(ACTIVE_JOB_KEY);
      } catch (_) {}
    }

    function loadActiveJobId() {
      try {
        return localStorage.getItem(ACTIVE_JOB_KEY) || "";
      } catch (_) {
        return "";
      }
    }

    function saveActiveJobInfo(info) {
      try {
        if (info) localStorage.setItem(ACTIVE_INFO_KEY, JSON.stringify(info));
        else localStorage.removeItem(ACTIVE_INFO_KEY);
      } catch (_) {}
    }

    function loadActiveJobInfo() {
      try {
        const raw = localStorage.getItem(ACTIVE_INFO_KEY);
        return raw ? JSON.parse(raw) : null;
      } catch (_) {
        return null;
      }
    }

    function loadShareHistory() {
      try {
        const raw = localStorage.getItem(HISTORY_KEY);
        const parsed = raw ? JSON.parse(raw) : [];
        return Array.isArray(parsed) ? parsed : [];
      } catch (_) {
        return [];
      }
    }

    function saveShareHistory(items) {
      try {
        localStorage.setItem(HISTORY_KEY, JSON.stringify(items.slice(0, HISTORY_LIMIT)));
      } catch (_) {}
    }

    function addShareHistoryEntry(st, info) {
      if (!st || !st.share_url) return;
      const meta = info || currentVideoInfo || null;
      const entry = {
        share_url: st.share_url,
        filename: st.filename || "video",
        human_size: st.human_size || "",
        expires_at: st.expires_at || "",
        title: (meta && meta.title) || "",
        uploader: (meta && meta.uploader) || "",
        duration: meta && meta.duration != null ? meta.duration : null,
        thumbnail: (meta && meta.thumbnail) || "",
        created_at: new Date().toISOString(),
      };
      const items = loadShareHistory().filter((x) => x && x.share_url !== entry.share_url);
      items.unshift(entry);
      saveShareHistory(items);
      renderShareHistory();
    }

    function removeShareHistoryEntry(url) {
      const items = loadShareHistory().filter((x) => x && x.share_url !== url);
      saveShareHistory(items);
      renderShareHistory();
    }

    function renderShareHistory() {
      if (!historyBox || !historyList) return;
      const items = loadShareHistory().filter((x) => x && x.share_url);
      historyList.textContent = "";
      if (items.length === 0) {
        historyBox.style.display = "none";
        return;
      }
      historyBox.style.display = "block";
      const nowMs = Date.now();
      for (const item of items) {
        const expMs = item.expires_at ? Date.parse(item.expires_at) : NaN;
        const isExpired = !Number.isNaN(expMs) && expMs <= nowMs;

        const row = document.createElement("div");
        row.className = `history-item${isExpired ? " is-expired" : ""}`;

        const body = document.createElement("div");
        body.className = "history-item-body";

        if (item.thumbnail) {
          const img = document.createElement("img");
          img.className = "history-thumb";
          img.src = item.thumbnail;
          img.alt = "";
          img.loading = "lazy";
          body.appendChild(img);
        }

        const main = document.createElement("div");
        main.className = "history-item-main";

        const top = document.createElement("div");
        top.className = "history-item-top";

        const nameEl = document.createElement("span");
        nameEl.className = "history-name";
        const displayTitle = item.title || item.filename;
        nameEl.textContent = `${displayTitle}${item.human_size ? ` (${item.human_size})` : ""}`;
        top.appendChild(nameEl);

        const expInfo = formatExpiryInfo(item.expires_at);
        if (expInfo) {
          const expEl = document.createElement("span");
          expEl.className = `history-expiry${isExpired ? " is-expired" : ""}`;
          expEl.textContent = `期限: ${expInfo.abs}${expInfo.rel}`;
          top.appendChild(expEl);
        }
        main.appendChild(top);

        const metaParts = [];
        if (item.uploader) metaParts.push(item.uploader);
        if (item.duration != null) metaParts.push(formatDuration(item.duration));
        if (item.title && item.filename) metaParts.push(item.filename);
        if (metaParts.length > 0) {
          const metaEl = document.createElement("div");
          metaEl.className = "history-meta";
          metaEl.textContent = metaParts.join(" / ");
          main.appendChild(metaEl);
        }

        const actions = document.createElement("div");
        actions.className = "history-item-actions";

        const linkEl = document.createElement("a");
        linkEl.className = "history-link";
        linkEl.href = item.share_url;
        linkEl.target = "_blank";
        linkEl.rel = "noopener noreferrer";
        linkEl.textContent = item.share_url;
        actions.appendChild(linkEl);

        const copyBtnEl = document.createElement("button");
        copyBtnEl.type = "button";
        copyBtnEl.className = "btn-mini";
        copyBtnEl.textContent = "コピー";
        copyBtnEl.addEventListener("click", async () => {
          try {
            await navigator.clipboard.writeText(item.share_url);
            copyBtnEl.textContent = "コピー済";
            setTimeout(() => { copyBtnEl.textContent = "コピー"; }, 1200);
          } catch (_) {
            copyBtnEl.textContent = "失敗";
            setTimeout(() => { copyBtnEl.textContent = "コピー"; }, 1200);
          }
        });
        actions.appendChild(copyBtnEl);

        const delBtnEl = document.createElement("button");
        delBtnEl.type = "button";
        delBtnEl.className = "btn-mini btn-mini-danger";
        delBtnEl.textContent = "削除";
        delBtnEl.addEventListener("click", () => removeShareHistoryEntry(item.share_url));
        actions.appendChild(delBtnEl);

        main.appendChild(actions);
        body.appendChild(main);
        row.appendChild(body);
        historyList.appendChild(row);
      }
    }

    if (historyClearBtn) {
      historyClearBtn.addEventListener("click", () => {
        saveShareHistory([]);
        renderShareHistory();
      });
    }

    function renderShareBox(st) {
      shareMeta.textContent = `アップロード完了: ${st.filename}${st.human_size ? ` (${st.human_size})` : ""}`;
      const expInfo = formatExpiryInfo(st.expires_at);
      if (expInfo) {
        shareExpiry.textContent = "";
        const label = document.createElement("strong");
        label.textContent = "有効期限: ";
        shareExpiry.appendChild(label);
        shareExpiry.appendChild(document.createTextNode(expInfo.abs));
        if (expInfo.rel) {
          const relSpan = document.createElement("span");
          relSpan.className = "expiry-rel";
          relSpan.textContent = expInfo.rel;
          shareExpiry.appendChild(relSpan);
        }
        shareExpiry.style.display = "block";
      } else {
        shareExpiry.style.display = "none";
      }
      shareLink.href = st.share_url;
      shareLink.textContent = st.share_url;
      shareBox.style.display = "block";
    }

    function startJobPolling(jobId, isResume, jobInfo) {
      if (!jobId) return;
      if (pollTimer) clearInterval(pollTimer);
      currentJobId = jobId;
      saveActiveJobId(jobId);
      const activeInfo = jobInfo || (isResume ? loadActiveJobInfo() : currentVideoInfo) || null;
      if (activeInfo) {
        currentVideoInfo = activeInfo;
        saveActiveJobInfo(activeInfo);
        if (isResume) renderPreviewInfo(activeInfo);
      }
      cancelBtn.disabled = false;
      downloadBtn.disabled = true;
      fetchBtn.disabled = true;
      progressWrap.style.display = "block";
      if (isResume) {
        progressLabel.textContent = "前回のジョブに再接続中...";
        progressStats.textContent = "";
      }

      let pollErrors = 0;
      const pollOnce = async () => {
        try {
          const stRes = await fetch(`/api/status/${jobId}`);
          const st = await parseJsonSafe(stRes);
          if (!stRes.ok) throw new Error(st.error || "状態取得エラー");
          pollErrors = 0;

          progressFill.style.width = `${Math.min(100, st.progress || 0)}%`;

          if (st.status === "queued") {
            progressLabel.textContent = "待機中...";
          } else if (st.status === "downloading") {
            progressLabel.textContent = `ダウンロード中 (${(st.progress || 0).toFixed(1)}%)`;
            progressStats.textContent = [st.speed, st.eta ? `残り ${st.eta}` : ""].filter(Boolean).join(" / ");
          } else if (st.status === "processing") {
            progressLabel.textContent = "変換・結合処理中...";
            progressStats.textContent = "";
          } else if (st.status === "uploading") {
            progressLabel.textContent = `storage.to へアップロード中 (${(st.progress || 0).toFixed(1)}%)`;
            progressStats.textContent = st.speed || "";
          } else if (st.status === "done") {
            clearInterval(pollTimer);
            pollTimer = null;
            currentJobId = "";
            saveActiveJobId("");
            saveActiveJobInfo(null);
            progressFill.style.width = "100%";
            progressLabel.textContent = "完了";
            progressStats.textContent = "";

            renderShareBox(st);
            addShareHistoryEntry(st, activeInfo);

            downloadBtn.disabled = false;
            fetchBtn.disabled = false;
          } else if (st.status === "cancelled") {
            clearInterval(pollTimer);
            pollTimer = null;
            currentJobId = "";
            saveActiveJobId("");
            saveActiveJobInfo(null);
            progressWrap.style.display = "none";
            setStatus(st.error || "処理をキャンセルしました。", "info");
            downloadBtn.disabled = false;
            fetchBtn.disabled = false;
            loadVpns();
          } else if (st.status === "error") {
            clearInterval(pollTimer);
            pollTimer = null;
            currentJobId = "";
            saveActiveJobId("");
            saveActiveJobInfo(null);
            progressWrap.style.display = "none";
            setStatus(st.error || "処理に失敗しました", "error");
            downloadBtn.disabled = false;
            fetchBtn.disabled = false;
          }
        } catch (pollErr) {
          pollErrors += 1;
          const notFound = /見つかりません|404/.test(pollErr.message || "");
          if (pollErrors <= 10 && !notFound) {
            progressStats.textContent = `通信再試行中 (${pollErrors}/10)...`;
            return;
          }
          clearInterval(pollTimer);
          pollTimer = null;
          currentJobId = "";
          saveActiveJobId("");
          saveActiveJobInfo(null);
          progressWrap.style.display = "none";
          if (isResume && notFound) {
            setStatus("前回のジョブは既に終了しているか見つかりませんでした。", "info");
          } else {
            setStatus(pollErr.message, "error");
          }
          downloadBtn.disabled = false;
          fetchBtn.disabled = false;
        }
      };

      pollOnce();
      pollTimer = setInterval(pollOnce, 1000);
    }

    renderShareHistory();
    const savedActiveJobId = loadActiveJobId();
    if (savedActiveJobId) {
      startJobPolling(savedActiveJobId, true, loadActiveJobInfo());
    }
  </script>
</body>
</html>
