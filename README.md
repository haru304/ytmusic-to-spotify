# YouTube Music → Spotify お気に入り移行

YouTube Music で集めた曲を、Spotify の **「お気に入りの曲」** へまとめて移すスクリプトです。
Python の標準ライブラリだけで動きます（追加のインストールは不要）。

自分のライブラリ **1,156曲** を、これで実際に移しました。

## ストーリー

- **きっかけ**：2026年11月、YouTube Music から Spotify に乗り換えることにした。
- **困りごと**：お気に入りは1,156曲。曲を移すサービスには、無料だと曲数に上限があるものがあり、どの曲がどの版（ライブ版・カバーなど）に当てられたかも、移したあとで確かめにくい。
- **作ったもの**：確実に同じ曲と言えるものだけを Spotify のお気に入りに入れ、1曲ずつ判定を CSV に残すスクリプト。
- **使ってみて**：979曲を移した。途中で Spotify の1日の上限に当たったが、翌日に自動で再開して完走した。見直すと、カタカナ表記のせいで取りこぼした曲が5曲あり、英語の表記でも探し直すように直した。

## 既存のサービスと、このスクリプトの方針

YouTube Music から Spotify に乗り換えるとき、曲を移すサービスはいくつかあります。ただ、2026年12月に各社の公式ページで確かめたところ、次のような制限がありました。

| サービス | 無料で移せる範囲 | 「お気に入り」の移行 | 有料の最安 |
|---|---|---|---|
| [TuneMyMusic](https://www.tunemymusic.com/help) | **最大500曲**（1回ごとかアカウント全体かは書かれていない） | 有料プランの説明に含まれている | 年$24（月$2相当） |
| [Soundiiz](https://soundiiz.com/pricing) | **1回に1つのプレイリスト、1つにつき200曲まで** | 無料プランは対象外 | 年€39 |
| [FreeYourMusic](https://freeyourmusic.com/help/transfers/free-limit-and-what-counts-as-a-song) | 上限なしで無料（2026年11月15日更新のヘルプによる） | 無料 | — |

TuneMyMusic と Soundiiz の無料枠では、1,000曲を超えるライブラリは一度に移しきれません。FreeYourMusic は無料でも移せるとしていますが、どのサービスも、自分の音楽アカウントへの接続を外部のサービスに許すことになります。

もう一つの問題は、**どの曲がどの版に当てられたのか、移したあとで確かめにくい**ことです。ライブ版・カバー・リマスターが混ざると、気づかないまま別の版がお気に入りに入ります。

そこで、次の方針で自分用に書きました。

- 入れ先は Spotify の「お気に入りの曲」だけ（プレイリストは作らない）。おすすめ機能がお気に入りを見て学ぶため
- **確実に同じ曲だと言えるものだけ入れる。**版が違う・アーティストがずれるものは「怪しいので入れない」
- Spotify に無い曲は何もしない
- 1曲ずつ、**何をどう判定したかを CSV に残す**。途中で止まっても続きから再開できる
- 曲数の上限なし。Spotify との接続は自分で作った開発者用アプリだけを使い、外部のサービスを通さない

## 結果

| | 曲数 |
|---|---|
| YouTube Music のライブラリ | 1,156 |
| Spotify のお気に入りに入れた | 979 |
| もともとお気に入りに入っていた | 157 |
| 入れなかった（怪しい 12・Spotify に無い 8） | 20 |

- 2026年11月17日に始め、**490曲目で Spotify の1日の上限**に当たって「約24時間待て」と言われました。そこで止めて結果を保存し、翌日タスクスケジューラで自動再開して完走しています（下の「1日の上限で止まったら」）。
- 入れなかった20曲は、`output/移行結果.md` の一覧を見て、手で確かめられます。

### 使ってみて分かった問題と、その直し方

入れなかった12曲を見直すと、**5曲は本当は同じ曲**でした。原因は、Spotify が日本向けに**海外アーティスト名をカタカナで返す**ことです。

| YouTube 側 | Spotify の検索結果（日本向け） | 当時の判定 |
|---|---|---|
| `Example Song` / The Examples | `Example Song` / ジ・イグザンプルズ | アーティストが違う → 入れない |

（例は架空の名前です）

そこで、次のように直しました。

1. まず日本向けの表記で探す（日本の曲は日本語の表記で当てたいため）
2. 決まらなければ、**同じ検索を英語の表記でもう一度**行う（`Accept-Language: en`）
3. 英語で返ってきた名前を、**同じ曲（同じ URI）の別名**として足し、両方の名前で比べる

直したあと、本物の Spotify で検索だけ行って確かめました（お気に入りには入れていません）。

| | 直す前 | 直したあと |
|---|---|---|
| カタカナ表記で取りこぼした5曲 | 5曲とも「怪しい」 | **5曲とも正しく判定** |
| 前に入れた曲から選んだ10曲 | 10曲とも入れた | 10曲とも同じ曲を選ぶ（変化なし） |
| YouTube 側の曲名がカタカナの洋楽1曲 | Spotify に無い | **Spotify に無いまま**（残る課題） |

## 仕組み

```mermaid
flowchart LR
  T["Google Takeout<br>music library songs.csv"] --> R["resolve<br>曲名表を作る"]
  R --> C[("output/曲名表.csv")]
  C --> M["migrate<br>1曲ずつ検索・判定"]
  M -->|"同じ曲と言えるものだけ"| S["Spotify<br>お気に入りの曲"]
  M --> O[("output/移行結果.csv<br>output/移行結果.md")]
```

### 同じ曲かどうかの判定（`judge`）

Spotify の検索結果（最大10件）を上から見て、次をすべて満たす最初の曲を選びます。

| 確かめること | 例 |
|---|---|
| 曲名が同じ（全角半角・大文字小文字・記号の違いは無視。`- 2011 Remaster`・`(feat. X)` は外して比べる） | `ＳＵＮＦＬＯＷＥＲ` と `sunflower` は同じ |
| アーティストが同じ（英語の別名も含めて比べる） | `The Examples` と `ジ・イグザンプルズ`（英語名 `The Examples`）は同じ |
| Spotify 側だけがライブ・アコースティック・リミックスなどの**別の版**でない | 原曲を聴いていたのに `- Live` は選ばない |
| YouTube 側が「歌ってみた」「弾き語り」などの**原曲でない動画**でない | カバー動画から原曲を入れない |
| YouTube 側がライブ版なら、Spotify 側も同じライブ版 | ライブ版を聴いていたのに原曲は入れない |

条件の一部だけ合う候補があれば「怪しいので入れない」、曲名が合う候補が無ければ「Spotify に無い」とします。

### 1日の上限で止まったら

Spotify が `429`（混んでいる）を返したとき、待ち時間が5分以内なら待って続け、それより長ければ**結果を保存して止めます**。
もう一度 `migrate` を実行すれば、`output/移行結果.csv` を読んで、終わった曲を飛ばして続きから再開します。

翌日に自動で再開させるには、Windows のタスクスケジューラに `run_scheduled.py` を登録します。出力は `output/自動実行ログ.txt` に追記されます。

```powershell
cd C:\path\to\ytmusic-to-spotify
```

```powershell
schtasks /Create /TN "Spotify移行の続き" /SC ONCE /SD 2026/11/18 /ST 18:10 /TR "\"C:\path\to\python.exe\" \"C:\path\to\ytmusic-to-spotify\run_scheduled.py\""
```

日付と時刻は、止まったときに表示される「○○以降にもう一度」に合わせてください。終わったら `schtasks /Delete /TN "Spotify移行の続き"` で消します。

## 使い方

### 1. Spotify のアプリを作る（無料・最初の1回だけ）

1. [Spotify for Developers のダッシュボード](https://developer.spotify.com/dashboard)で「Create app」を押す
2. Redirect URI に `http://127.0.0.1:8888/callback` を入れ、使う API に「Web API」を選ぶ
3. 表示された **Client ID** を、このフォルダの `config.local.json` に書く（Git には入りません）

```json
{"client_id": "ここにClient ID"}
```

> 2026年2月から、開発者用アプリは**作った本人が Spotify Premium に入っていないと動きません**（[Spotify：February 2026 の変更](https://developer.spotify.com/documentation/web-api/tutorials/february-2026-migration-guide)）。
> ログインは PKCE 方式なので、Client Secret は使いません。

### 2. YouTube Music の曲を書き出す

1. [Google Takeout](https://takeout.google.com/) で「YouTube と YouTube Music」だけを選んで書き出す
2. 届いた zip の中の `YouTube と YouTube Music/music (library and uploads)/music library songs.csv` を使う

Takeout では「高く評価した曲」を直接書き出せないため、ライブラリの曲（曲名・アルバム・アーティストつき）を使います。
再生リストの CSV（動画 ID と追加日時だけのもの）も読めます。その場合は YouTube の oEmbed（ログイン不要）で動画 ID から動画名とチャンネル名を引きます。

### 3. 実行する

```powershell
cd C:\path\to\ytmusic-to-spotify
```

```powershell
python migrate.py resolve "C:\path\to\music library songs.csv"
```

```powershell
python migrate.py migrate
```

- `resolve`：曲名表 `output/曲名表.csv` を作る（Spotify にはつながない）
- `migrate`：初回はブラウザで Spotify のログイン画面が開くので「同意する」を押す。そのあと1曲ずつ検索して、同じ曲と言えるものをお気に入りに入れる
- 終わると `output/移行結果.md` に集計と、入れなかった曲の一覧（理由と Spotify の候補つき）が出る

追加日時の順番を保つため、1曲ごとに約1秒あけて入れます。1,000曲で20分ほどです（1日の上限に当たらなければ）。

### できるファイル

| ファイル | 中身 |
|---|---|
| `config.local.json` | Client ID（自分で作る） |
| `token.local.json` | ログインの控え（自動） |
| `oembed_cache.local.json` | 動画名の控え（自動） |
| `output/曲名表.csv` | 移す曲の一覧 |
| `output/移行結果.csv` | 1曲1行の判定結果。再開のときもここを読む |
| `output/移行結果.md` | 集計と、入れなかった曲の一覧 |

`*.local.json` と `output/` は `.gitignore` で Git から外しています。

## テスト

Spotify につながずに、判定と CSV の読み込みを確かめます（曲名はすべて架空）。

```powershell
python test_matching.py
```

- 判定の21通り（版の違い・カバー・カタカナ表記など）
- 英語の表記で探し直して、同じ曲に別名を足すこと（偽の Spotify を使う）
- Takeout の4つの形式の読み込み

## ライセンス

MIT
