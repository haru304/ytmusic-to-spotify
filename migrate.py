"""YouTube Music の曲を、Spotify の「お気に入りの曲」へ移す。

使い方（詳しくは README.md）
  python migrate.py resolve "<Takeoutの music library songs.csv>"   # 曲名表を作る（Spotify不要）
  python migrate.py migrate                                           # Spotifyのお気に入りへ入れる

方針
  - 入れ先は Spotify の「お気に入りの曲」だけ（プレイリストは作らない）
  - 確実に同じ曲だと言えるものだけ入れる。版が違う・アーティストがずれるものは「怪しいので入れない」
  - Spotify に無い曲は何もしない
  - どの曲をどう判定したかは、1曲ずつ output/移行結果.csv に残す（途中で止まっても続きから再開できる）
標準ライブラリだけで動く（追加のインストール不要）。
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import http.server
import json
import re
import secrets
import ssl
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "output"
RESOLVED_CSV = OUT_DIR / "曲名表.csv"          # resolve の出力
RESULT_CSV = OUT_DIR / "移行結果.csv"          # migrate の出力（1曲1行）
RESULT_MD = OUT_DIR / "移行結果.md"            # migrate の集計
CONFIG = HERE / "config.local.json"           # {"client_id": "..."}（Gitに入らない）
TOKEN = HERE / "token.local.json"             # ログインの控え（Gitに入らない）
OEMBED_CACHE = HERE / "oembed_cache.local.json"

REDIRECT_URI = "http://127.0.0.1:8888/callback"
SCOPES = "user-library-modify"
MARKET = "JP"
ADD_INTERVAL_SEC = 1.1   # 追加日時が1秒単位なので、1曲ずつ間をあけて表の順番を保つ

# ---------------------------------------------------------------- 文字の比べ方

# 版が違うことを示す言葉。Spotify側にだけ付いていたら別の版とみなす
VERSION_MARKERS = [
    "live", "ライブ", "acoustic", "アコースティック", "remix", "リミックス",
    "instrumental", "inst", "off vocal", "カラオケ", "karaoke", "demo", "デモ",
    "tv size", "tvsize", "tv ver", "short ver", "弾き語り", "cover", "カバー",
    "piano ver", "orchestra", "english ver", "self cover", "セルフカバー",
    "sped up", "slowed", "nightcore", "edit",
]
# YouTube側の動画名にあったら、聴いていたのは原曲ではない可能性が高い
SOURCE_ONLY_MARKERS = [
    "歌ってみた", "弾いてみた", "叩いてみた", "踊ってみた", "cover", "カバー",
    "live", "ライブ", "弾き語り", "piano", "ピアノ", "remix", "nightcore",
    "sped up", "slowed", "acoustic", "short", "tv size", "1時間", "耐久",
]
# 動画名から外す飾り
DECORATIONS = [
    r"official\s*music\s*video", r"official\s*video", r"music\s*video",
    r"official\s*audio", r"official\s*lyric\s*video", r"lyric\s*video",
    r"lyrics?", r"\bmv\b", r"\bpv\b", r"\bfull\b", r"official", r"audio",
    r"\bhd\b", r"\b4k\b", r"公式", r"ミュージックビデオ", r"歌詞付き?",
]
CHANNEL_DECORATIONS = [
    r"\s*-\s*topic$", r"official\s*(youtube)?\s*channel", r"official", r"公式",
    r"チャンネル", r"channel", r"vevo$", r"\bmusic$", r"\brecords?$",
]


def norm(s: str) -> str:
    """全角半角・大文字小文字・空白・記号の違いを消して比べられる形にする。"""
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = s.replace("&", "and")
    return "".join(ch for ch in s if ch.isalnum())


def has_marker(text: str, markers: list[str]) -> str | None:
    t = unicodedata.normalize("NFKC", text or "").lower()
    for m in markers:
        if m == "edit":
            if re.search(r"\bedit\b", t):
                return m
            continue
        if m in t:
            return m
    return None


def strip_brackets(s: str) -> str:
    """【】［］[] の中身は飾りなので消す。（）はfeat.などだけ消す。"""
    s = re.sub(r"【[^】]*】|\[[^\]]*\]|［[^］]*］", " ", s)
    s = re.sub(r"[\(（][^)）]*(feat|ft\.|with|prod|official|mv|music video|from)[^)）]*[\)）]", " ", s, flags=re.I)
    return s


def strip_spotify_suffix(name: str) -> str:
    """Spotify の曲名から「- 2011 Remaster」「(feat. X)」などを外す。"""
    n = re.sub(r"\s+-\s+.*remaster.*$", "", name, flags=re.I)
    n = re.sub(r"\s+-\s+from\s.*$", "", n, flags=re.I)
    n = re.sub(r"[\(（][^)）]*(feat\.?|ft\.|with |remaster)[^)）]*[\)）]", "", n, flags=re.I)
    return n.strip()


def base_title(name: str) -> str:
    """版を示す後ろの部分（「- Live」「(Acoustic Ver.)」など）も外した曲名。"""
    n = strip_spotify_suffix(name)
    n = re.sub(r"\s+-\s+[^-]*$", lambda m: "" if has_marker(m.group(0), VERSION_MARKERS) else m.group(0), n)
    n = re.sub(r"[\(（\[［][^)）\]］]*[\)）\]］]", lambda m: "" if has_marker(m.group(0), VERSION_MARKERS) else m.group(0), n)
    return n.strip()


def clean_channel(author: str) -> str:
    a = unicodedata.normalize("NFKC", author or "")
    for pat in CHANNEL_DECORATIONS:
        a = re.sub(pat, "", a, flags=re.I)
    return a.strip(" /|｜-")


def title_parts(video_title: str) -> list[str]:
    """MVの動画名から、曲名の候補を取り出す。"""
    t = unicodedata.normalize("NFKC", video_title or "")
    quoted = re.findall(r"「([^」]+)」|『([^』]+)』", t)
    parts = [q[0] or q[1] for q in quoted]
    t2 = strip_brackets(t)
    for pat in DECORATIONS:
        t2 = re.sub(pat, " ", t2, flags=re.I)
    t2 = re.sub(r"[「」『』\"“”]", " ", t2)
    for p in re.split(r"\s[-–—/／|｜]\s|\s*[／｜|]\s*|\s+-\s+", t2):
        p = p.strip(" ()（）-")
        if p:
            parts.append(p)
    whole = t2.strip(" ()（）-")
    if whole:
        parts.append(whole)
    # 「(4K Remaster)」のような括弧を全部外した形も候補にする（ライブ等は別の所で弾く）
    parts += [re.sub(r"[\(（][^)）]*(?:[\)）]|$)", "", p).strip() for p in list(parts)]
    seen, out = set(), []
    for p in parts:
        if norm(p) and norm(p) not in seen:
            seen.add(norm(p))
            out.append(p)
    return out


def describe_source(video_title: str, author: str) -> dict:
    """YouTube側の1曲を「何の曲か」の形にする。"""
    author = author or ""
    if author.endswith(" - Topic"):
        # YouTube Music の公式音源。動画名＝曲名、チャンネル名＝アーティスト
        return {
            "kind": "公式音源",
            "titles": [strip_brackets(video_title).strip() or video_title],
            "artist_hints": [author[: -len(" - Topic")]],
            "query": f"{video_title} {author[: -len(' - Topic')]}",
        }
    ch = clean_channel(author)
    parts = title_parts(video_title)
    return {
        "kind": "動画",
        "titles": parts,
        "artist_hints": [ch] + parts,
        "query": " ".join([parts[0] if parts else video_title, ch]).strip(),
    }


def candidate_names(c: dict) -> list[str]:
    """候補の曲名。日本向けの表記に加え、英語で引き直したときの表記も含める。"""
    return [n for n in [c.get("name", "")] + c.get("alt_names", []) if n]


def candidate_artists(c: dict) -> list[str]:
    """候補のアーティスト名。Spotifyは日本向けに海外アーティストをカタカナで返す
    （例：英語名のバンドがカタカナ表記で返る）ので、英語で引き直した名前も合わせて比べる。"""
    return [a.get("name", "") for a in c.get("artists", [])] + c.get("alt_artists", [])


def judge(source_title: str, source_author: str, candidates: list[dict]) -> dict:
    """Spotifyの候補から、YouTube側の曲と確実に同じものを1つ選ぶ。

    返り値の status: matched（入れる）/ ambiguous（怪しいので入れない）/ not_found
    """
    src = describe_source(source_title, source_author)
    src_titles = {norm(t) for t in src["titles"] if len(norm(t)) >= 1}
    hint_text = norm(" ".join([source_title, source_author] + src["artist_hints"]))
    src_marker = has_marker(source_title, SOURCE_ONLY_MARKERS)
    near = None
    for c in candidates:
        name = next((n for n in candidate_names(c)
                     if norm(n) in src_titles or norm(strip_spotify_suffix(n)) in src_titles
                     or norm(base_title(n)) in src_titles), None)
        if name is None:
            continue
        artists = candidate_artists(c)
        if src["kind"] == "公式音源":
            want = norm(src["artist_hints"][0])
            artist_ok = any(norm(a) == want or (norm(a) and norm(a) in want) for a in artists)
        else:
            artist_ok = any(len(norm(a)) >= 2 and norm(a) in hint_text for a in artists)
        shown = ", ".join(a.get("name", "") for a in c.get("artists", []))
        cand_marker = has_marker(name, VERSION_MARKERS)
        src_has_same = cand_marker and has_marker(source_title, [cand_marker])
        if not artist_ok:
            near = near or {"reason": f"曲名は同じだがアーティストが違う（{shown}）", "c": c}
            continue
        if cand_marker and not src_has_same:
            near = near or {"reason": f"Spotify側が別の版（{cand_marker}）", "c": c}
            continue
        if src["kind"] == "動画" and src_marker and not has_marker(name, [src_marker]):
            near = near or {"reason": f"YouTube側が原曲ではない可能性（{src_marker}）", "c": c}
            continue
        # YouTube側がライブ版などなのに、Spotify側が原曲（など別の版）なら入れない
        src_ver = has_marker(source_title, VERSION_MARKERS)
        if src_ver and not has_marker(name, [src_ver]):
            near = near or {"reason": f"YouTube側は別の版（{src_ver}）だがSpotify側に無い", "c": c}
            continue
        return {"status": "matched", "c": c, "kind": src["kind"], "reason": ""}
    if near:
        return {"status": "ambiguous", "c": near["c"], "kind": src["kind"], "reason": near["reason"]}
    return {"status": "not_found", "c": None, "kind": src["kind"], "reason": "Spotifyで見つからない"}


# ---------------------------------------------------------------- Takeout の読み込み

def read_takeout_csv(path: Path) -> list[dict]:
    """TakeoutのCSVを読む。音楽ライブラリの曲（曲名・アーティストつき）と、
    再生リスト（動画IDと追加日時だけ）の両方に対応。列名は英語・日本語のどちらでもよい。"""
    raw = path.read_bytes().decode("utf-8-sig")
    lines = raw.splitlines()
    # 古い形式は先頭に再生リストの情報が数行あり、空行のあとに曲の表が続く
    start = 0
    for i, line in enumerate(lines):
        low = line.lower()
        if ("video id" in low or "動画 id" in low or "動画id" in low):
            start = i
            break
    rows = list(csv.reader(lines[start:]))
    if not rows:
        return []
    header = [h.strip() for h in rows[0]]
    id_col = next(i for i, h in enumerate(header) if "id" in h.lower())
    low = [h.lower() for h in header]
    if "song title" in low:
        # 音楽ライブラリの曲（music library songs.csv）：曲名・アルバム・アーティストつき、日時なし
        t_col = low.index("song title")
        al_col = low.index("album title") if "album title" in low else None
        ar_cols = [i for i, h in enumerate(low) if h.startswith("artist name")]
        items = []
        for n, r in enumerate(rows[1:]):
            if len(r) <= id_col or not r[id_col].strip():
                continue
            artists = [r[i].strip() for i in ar_cols if i < len(r) and r[i].strip()]
            items.append({
                "file_order": n, "video_id": r[id_col].strip(), "liked_at": "",
                "title": r[t_col].strip(), "artists": artists,
                "album": r[al_col].strip() if al_col is not None and al_col < len(r) else "",
            })
        return items
    ts_col = next((i for i, h in enumerate(header) if i != id_col and (
        any(k in h.lower() for k in ("timestamp", "added", "time")) or
        any(k in h for k in ("タイムスタンプ", "日時", "追加")))), None)
    items = []
    for n, r in enumerate(rows[1:]):
        if len(r) <= id_col or not r[id_col].strip():
            continue
        items.append({
            "file_order": n,
            "video_id": r[id_col].strip(),
            "liked_at": r[ts_col].strip() if ts_col is not None and len(r) > ts_col else "",
        })
    return items


class RateLimited(Exception):
    """Spotifyに長く待つよう言われた（1日の上限など）。結果を保存して止める。"""


def _ssl_context():
    """Windows の Python では Spotify の証明書を確かめられないことがあった。
    certifi が入っていればその証明書リストを使う。"""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


SSL_CTX = _ssl_context()


def http_json(url: str, *, method: str = "GET", headers: dict | None = None,
              data: bytes | None = None, retries: int = 5):
    for attempt in range(retries):
        req = urllib.request.Request(url, method=method, headers=headers or {}, data=data)
        try:
            with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as res:
                body = res.read()
                return res.status, (json.loads(body) if body else None)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = int(e.headers.get("Retry-After", "5")) + 1
                if wait > 300:
                    # 実際に490曲目で「約24時間待て」と言われた。待たずに止めて、あとで再開する
                    raise RateLimited(wait)
                print(f"  混んでいるので {wait} 秒待ちます")
                time.sleep(wait)
                continue
            if e.code >= 500 and attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
                continue
            body = e.read().decode("utf-8", "replace")
            return e.code, {"error": body}
        except urllib.error.URLError:
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    return 429, {"error": "retry limit"}


def oembed(video_id: str, cache: dict) -> dict:
    """動画IDから動画名とチャンネル名を引く（YouTubeの公開の仕組み。ログイン不要）。"""
    if video_id in cache:
        return cache[video_id]
    url = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(
        f"https://music.youtube.com/watch?v={video_id}", safe="")
    status, data = http_json(url)
    if status == 200 and data:
        info = {"title": data.get("title", ""), "author": data.get("author_name", "")}
    else:
        info = {"title": "", "author": "", "error": f"HTTP {status}（非公開・削除済みの可能性）"}
    cache[video_id] = info
    return info


def cmd_resolve(args) -> None:
    src = Path(args.takeout_csv)
    items = read_takeout_csv(src)
    if not items:
        sys.exit(f"曲が読み取れませんでした: {src}")
    if any(i["liked_at"] for i in items):
        items.sort(key=lambda i: (i["liked_at"], i["file_order"]))
    else:
        print("※ 追加日時の列がありません。ファイルの並び順のまま扱います")
    cache = json.loads(OEMBED_CACHE.read_text("utf-8")) if OEMBED_CACHE.exists() else {}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with RESOLVED_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["順番", "動画ID", "評価した日時", "動画名", "チャンネル", "種類", "メモ"])
        for n, it in enumerate(items, 1):
            if it.get("title") and it.get("artists"):
                # ライブラリの曲は曲名とアーティストが分かっているので、公式音源として扱う（YouTubeに聞かない）
                author = f"{it['artists'][0]} - Topic"
                memo = " / ".join(x for x in [f"アルバム: {it['album']}" if it.get("album") else "",
                                              f"ほか: {', '.join(it['artists'][1:])}" if len(it["artists"]) > 1 else ""] if x)
                w.writerow([n, it["video_id"], "", it["title"], author, "公式音源", memo])
                continue
            info = oembed(it["video_id"], cache)
            kind = "公式音源" if info["author"].endswith(" - Topic") else ("取得失敗" if info.get("error") else "動画")
            w.writerow([n, it["video_id"], it["liked_at"], info["title"], info["author"], kind, info.get("error", "")])
            if n % 50 == 0:
                print(f"  {n}/{len(items)} 曲")
                OEMBED_CACHE.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
            time.sleep(0.05)
    OEMBED_CACHE.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
    print(f"できました: {RESOLVED_CSV}（{len(items)} 曲）")


# ---------------------------------------------------------------- Spotify のログイン

def load_client_id() -> str:
    if not CONFIG.exists():
        sys.exit(f"{CONFIG.name} がありません。README の「Spotifyのアプリを作る」で作ってください。")
    cid = json.loads(CONFIG.read_text("utf-8")).get("client_id", "").strip()
    if not cid:
        sys.exit(f"{CONFIG.name} に client_id が入っていません。")
    return cid


def login(client_id: str) -> dict:
    """PKCE方式でログイン（Client Secret は使わない）。ブラウザが開くので許可を押す。"""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    got: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("ログインできました。この画面は閉じてOKです。".encode("utf-8"))

        def log_message(self, *a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 8888), Handler)
    th = threading.Thread(target=server.handle_request, daemon=True)
    th.start()
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": client_id, "scope": SCOPES,
        "redirect_uri": REDIRECT_URI, "code_challenge_method": "S256",
        "code_challenge": challenge, "state": state,
    })
    print("ブラウザでSpotifyのログイン画面を開きます。「同意する」を押してください。")
    print("開かなければ、このURLをブラウザに貼ってください:\n" + url)
    webbrowser.open(url)
    th.join(timeout=300)
    server.server_close()
    if got.get("state") != state or "code" not in got:
        sys.exit(f"ログインできませんでした: {got.get('error', 'タイムアウト')}")
    return token_request(client_id, {
        "grant_type": "authorization_code", "code": got["code"],
        "redirect_uri": REDIRECT_URI, "code_verifier": verifier,
    })


def token_request(client_id: str, form: dict) -> dict:
    form = dict(form, client_id=client_id)
    status, data = http_json("https://accounts.spotify.com/api/token", method="POST",
                             headers={"Content-Type": "application/x-www-form-urlencoded"},
                             data=urllib.parse.urlencode(form).encode())
    if status != 200:
        sys.exit(f"ログインの手続きに失敗しました（HTTP {status}）: {data}")
    data["expires_at"] = time.time() + data.get("expires_in", 3600) - 60
    TOKEN.write_text(json.dumps(data), "utf-8")
    return data


class Spotify:
    def __init__(self, client_id: str):
        self.client_id = client_id
        self.tok = json.loads(TOKEN.read_text("utf-8")) if TOKEN.exists() else login(client_id)

    def _auth(self, lang: str) -> dict:
        if time.time() > self.tok.get("expires_at", 0):
            old_refresh = self.tok.get("refresh_token")
            self.tok = token_request(self.client_id, {"grant_type": "refresh_token", "refresh_token": old_refresh})
            if "refresh_token" not in self.tok:
                self.tok["refresh_token"] = old_refresh
                TOKEN.write_text(json.dumps(self.tok), "utf-8")
        return {"Authorization": f"Bearer {self.tok['access_token']}", "Accept-Language": lang}

    def call(self, method: str, path: str, params: dict | None = None, lang: str = "ja"):
        url = "https://api.spotify.com/v1" + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        status, data = http_json(url, method=method, headers=self._auth(lang))
        if status == 401:   # 期限切れ。もう一度だけやり直す
            self.tok["expires_at"] = 0
            status, data = http_json(url, method=method, headers=self._auth(lang))
        return status, data

    def search(self, q: str, lang: str = "ja") -> list[dict]:
        """曲を検索する。lang で、曲名・アーティスト名をどの言語の表記で返すかが変わる。"""
        status, data = self.call("GET", "/search", {"q": q, "type": "track", "market": MARKET, "limit": 10}, lang)
        if status != 200:
            raise RuntimeError(f"検索に失敗（HTTP {status}）: {data}")
        return (data or {}).get("tracks", {}).get("items", [])

    def save(self, uri: str) -> None:
        status, data = self.call("PUT", "/me/library", {"uris": uri})
        if status not in (200, 201, 204):
            raise RuntimeError(f"お気に入りへの追加に失敗（HTTP {status}）: {data}")


# ---------------------------------------------------------------- 移す

RESULT_HEADER = ["順番", "動画ID", "評価した日時", "動画名", "チャンネル", "結果", "理由",
                 "Spotifyの曲名", "Spotifyのアーティスト", "SpotifyのURI"]
STATUS_JA = {"added": "入れた", "ambiguous": "怪しいので入れない",
             "not_found": "Spotifyに無い", "unresolved": "曲名が取れない", "error": "エラー"}


def search_candidates(sp, title: str, author: str) -> list[dict]:
    """Spotifyで候補を集める。まず日本向けの表記で探し、決まらなければ英語の表記でも探し直す。

    日本向けの表記だけだと、海外アーティストがカタカナで返ってきて
    英語名とカタカナ表記が別人に見えてしまう（実際に5曲を取りこぼした）。
    英語で返ってきた名前は、同じ曲（同じURI）の alt_names / alt_artists に足して両方で比べる。
    """
    src = describe_source(title, author)
    queries = []
    if src["kind"] == "公式音源":
        queries.append(f'track:"{src["titles"][0]}" artist:"{src["artist_hints"][0]}"')
    queries.append(src["query"])
    by_uri: dict[str, dict] = {}
    out: list[dict] = []
    for lang in ("ja", "en"):
        for q in queries:
            for c in sp.search(q, lang):
                uri = c.get("uri")
                if uri not in by_uri:
                    c = dict(c, alt_names=[], alt_artists=[])
                    by_uri[uri] = c
                    out.append(c)
                elif lang != "ja":
                    base = by_uri[uri]
                    base["alt_names"].append(c.get("name", ""))
                    base["alt_artists"] += [a.get("name", "") for a in c.get("artists", [])]
            if judge(title, author, out)["status"] == "matched":
                return out
    return out


def cmd_migrate(args) -> None:
    if not RESOLVED_CSV.exists():
        sys.exit("先に resolve を実行してください（output/曲名表.csv がありません）。")
    with RESOLVED_CSV.open(encoding="utf-8-sig") as f:
        songs = list(csv.DictReader(f))
    done = {}
    if RESULT_CSV.exists():
        with RESULT_CSV.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                done[r["動画ID"]] = r
    sp = Spotify(load_client_id())
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    try:
        for i, s in enumerate(songs, 1):
            vid = s["動画ID"]
            prev = done.get(vid)
            if prev and prev["結果"] != STATUS_JA["error"]:
                rows.append(prev)
                continue
            row = {k: "" for k in RESULT_HEADER}
            row.update({"順番": s["順番"], "動画ID": vid, "評価した日時": s["評価した日時"],
                        "動画名": s["動画名"], "チャンネル": s["チャンネル"]})
            try:
                if not s["動画名"]:
                    row.update({"結果": STATUS_JA["unresolved"], "理由": s.get("メモ", "")})
                else:
                    cands = search_candidates(sp, s["動画名"], s["チャンネル"])
                    j = judge(s["動画名"], s["チャンネル"], cands)
                    c = j["c"] or {}
                    row.update({"理由": j["reason"], "Spotifyの曲名": c.get("name", ""),
                                "Spotifyのアーティスト": ", ".join(a["name"] for a in c.get("artists", [])),
                                "SpotifyのURI": c.get("uri", "")})
                    if j["status"] == "matched":
                        # すでにお気に入りの曲を入れ直しても重複はしないので、確認の呼び出しは省く
                        sp.save(c["uri"])
                        row["結果"] = STATUS_JA["added"]
                        time.sleep(ADD_INTERVAL_SEC)
                    else:
                        row["結果"] = STATUS_JA[j["status"]]
            except RuntimeError as e:
                row.update({"結果": STATUS_JA["error"], "理由": str(e)[:200]})
            rows.append(row)
            print(f"[{i}/{len(songs)}] {row['結果']}: {s['動画名'][:40]}")
            if i % 25 == 0:
                write_results(rows, songs[i:], done)
    except RateLimited as e:
        until = time.strftime("%m/%d %H:%M", time.localtime(time.time() + e.args[0]))
        print(f"Spotifyに{e.args[0]}秒待つよう言われたので止めました。{until}以降にもう一度 migrate を打てば続きから再開します。")
        return
    finally:
        write_results(rows, songs[len(rows):], done)
    print(f"終わりました。集計: {RESULT_MD}")


def write_results(rows: list[dict], rest: list[dict], done: dict) -> None:
    """途中で止まってもやり直せるよう、ここまでの結果を書き出す。"""
    with RESULT_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=RESULT_HEADER)
        w.writeheader()
        w.writerows(rows)
        for s in rest:   # まだの曲で、前回の結果があるものは残す
            if s["動画ID"] in done:
                w.writerow(done[s["動画ID"]])
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["結果"]] = counts.get(r["結果"], 0) + 1
    lines = [
        "# Spotify移行の結果", "",
        f"最終更新: {datetime.now():%Y-%m-%d %H:%M}（migrate.py が自動で書く）", "",
        "| 結果 | 曲数 |", "|---|---|",
    ]
    for k in STATUS_JA.values():
        lines.append(f"| {k} | {counts.get(k, 0)} |")
    lines.append(f"| 合計（処理済み） | {len(rows)} |")
    for k in ["怪しいので入れない", "Spotifyに無い", "曲名が取れない", "エラー"]:
        sub = [r for r in rows if r["結果"] == k]
        if not sub:
            continue
        lines += ["", f"## {k}（{len(sub)}曲）", "", "| 順番 | 動画名 | チャンネル | 理由 | Spotifyの候補 |", "|---|---|---|---|---|"]
        for r in sub:
            cand = f"{r['Spotifyの曲名']} / {r['Spotifyのアーティスト']}" if r["Spotifyの曲名"] else ""
            cells = [r["順番"], r["動画名"], r["チャンネル"], r["理由"], cand]
            lines.append("| " + " | ".join(c.replace("|", "／") for c in cells) + " |")
    RESULT_MD.write_text("\n".join(lines) + "\n", "utf-8")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("resolve", help="TakeoutのCSVから曲名表を作る（Spotify不要）")
    r.add_argument("takeout_csv")
    r.set_defaults(func=cmd_resolve)
    m = sub.add_parser("migrate", help="Spotifyのお気に入りへ入れる")
    m.set_defaults(func=cmd_migrate)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
