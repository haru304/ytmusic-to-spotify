"""migrate.py の「同じ曲かどうか」の判定を、Spotifyにつながずに確かめる。

python test_matching.py
曲名・アーティスト名はすべて架空のものです。
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from migrate import judge, read_takeout_csv, search_candidates, title_parts  # noqa: E402


def t(name, artists, uri=None, alt_names=(), alt_artists=()):
    c = {"name": name, "artists": [{"name": a} for a in artists], "uri": uri or f"spotify:track:{name}"}
    if alt_names or alt_artists:
        c["alt_names"] = list(alt_names)
        c["alt_artists"] = list(alt_artists)
    return c


CASES = [
    # (動画名, チャンネル, Spotifyの候補, 期待する結果, 説明)
    ("ひまわり畑", "架空バンド - Topic", [t("ひまわり畑", ["架空バンド"])], "matched", "公式音源そのまま"),
    ("ＳＵＮＦＬＯＷＥＲ", "Test - Topic", [t("sunflower", ["TEST"])], "matched", "全角・大文字の違い"),
    ("夜明けの歌", "Sample Band - Topic",
     [t("夜明けの歌 - Live", ["Sample Band"]), t("夜明けの歌", ["Sample Band"])],
     "matched", "ライブ版は飛ばして原曲を選ぶ"),
    ("夜明けの歌", "Sample Band - Topic",
     [t("夜明けの歌 - Live", ["Sample Band"])], "ambiguous", "ライブ版しか無ければ入れない"),
    ("星の観測", "架空バンド - Topic", [t("星の観測", ["別の歌手"])], "ambiguous", "アーティスト違いは入れない"),
    ("星の観測", "架空バンド - Topic", [t("車輪の歌", ["架空バンド"])], "not_found", "曲名が違えば無い扱い"),
    ("Song (feat. X)", "Band - Topic", [t("Song (feat. X)", ["Band", "X"])], "matched", "feat.の表記"),
    ("Old Song", "Band - Topic", [t("Old Song - 2011 Remaster", ["Band"])], "matched", "リマスターは同じ曲"),
    ("架空ユニット - 晴れの日 (MUSIC VIDEO)", "架空ユニット Official",
     [t("晴れの日", ["架空ユニット"])], "matched", "MVの動画名から曲名を取る"),
    ("Sample Band「花の名前」Official Music Video", "Sample Band",
     [t("花の名前", ["Sample Band"])], "matched", "「」で囲まれた曲名"),
    ("【歌ってみた】花の名前 / Sample Band covered by 誰か", "誰かのチャンネル",
     [t("花の名前", ["Sample Band"])], "ambiguous", "歌ってみたは原曲を入れない"),
    ("花の名前 弾き語り", "誰か", [t("花の名前", ["Sample Band"])], "not_found", "アーティストの手がかりが無い"),
    ("Example Artist - Example Song (Official Video) (4K Remaster)", "Example Artist",
     [t("Example Song", ["Example Artist"])], "matched", "括弧の飾りが2つ"),
    ("Band「Song」(Live at Budokan)", "Band", [t("Song", ["Band"])], "ambiguous", "ライブ動画は原曲を入れない"),
    ("海の歌 (Live from Stadium 2025)", "架空シンガー - Topic",
     [t("海の歌", ["架空シンガー"])], "ambiguous", "ライブ版を評価→原曲しか無ければ入れない"),
    ("海の歌 (Live from Stadium 2025)", "架空シンガー - Topic",
     [t("海の歌", ["架空シンガー"]), t("海の歌 (Live from Stadium 2025)", ["架空シンガー"])],
     "matched_live", "ライブ版を評価→同じライブ版を選ぶ"),
    ("【番組】ビットコインって使えるの？#249", "架空ポッドキャスト",
     [t("ビットコイン", ["誰か"])], "not_found", "ポッドキャストは入らない"),
    # --- 海外アーティストのカタカナ表記（実際の移行で取りこぼした型） ---
    ("Forever Song", "The Examples - Topic",
     [t("Forever Song", ["ジ・イグザンプルズ"])], "ambiguous",
     "日本向けの表記だけだとアーティストがカタカナで別人に見える"),
    ("Forever Song", "The Examples - Topic",
     [t("Forever Song", ["ジ・イグザンプルズ"], alt_artists=["The Examples"])], "matched",
     "英語で引き直した名前があれば同じ人と分かる"),
    ("Dance Dance", "Sample Singer - Topic",
     [t("ダンス・ダンス", ["サンプル・シンガー"], alt_names=["Dance Dance"], alt_artists=["Sample Singer"])], "matched",
     "曲名もカタカナで返ってきた場合"),
    ("Dance Dance", "Sample Singer - Topic",
     [t("ダンス・ダンス", ["サンプル・シンガー"], alt_names=["Dance Dance"], alt_artists=["別の歌手"])], "ambiguous",
     "英語の名前でもアーティストが違えば入れない"),
]


class FakeSpotify:
    """言語ごとに違う表記を返す偽のSpotify。呼ばれた言語を記録する。"""

    def __init__(self, by_lang):
        self.by_lang = by_lang
        self.calls = []

    def search(self, q, lang="ja"):
        self.calls.append(lang)
        return [dict(c) for c in self.by_lang.get(lang, [])]


def test_fallback():
    """ja で決まらなければ en で探し直し、同じ曲（同じURI）に英語の名前が足されること。"""
    bad = 0
    uri = "spotify:track:abc"
    sp = FakeSpotify({
        "ja": [t("フォーエバー・ソング", ["ジ・イグザンプルズ"], uri=uri)],
        "en": [t("Forever Song", ["The Examples"], uri=uri)],
    })
    cands = search_candidates(sp, "Forever Song", "The Examples - Topic")
    got = judge("Forever Song", "The Examples - Topic", cands)
    ok = (len(cands) == 1 and got["status"] == "matched" and "en" in sp.calls
          and cands[0]["alt_artists"] == ["The Examples"] and cands[0]["name"] == "フォーエバー・ソング")
    bad += not ok
    print(f"{'OK ' if ok else 'NG '} 英語で探し直して、同じ曲に英語の名前を足す: {got['status']} 呼んだ言語={sp.calls}")

    sp = FakeSpotify({"ja": [t("ひまわり畑", ["架空バンド"])], "en": []})
    search_candidates(sp, "ひまわり畑", "架空バンド - Topic")
    ok = sp.calls == ["ja"]
    bad += not ok
    print(f"{'OK ' if ok else 'NG '} 日本向けの表記で決まれば英語では探さない: 呼んだ言語={sp.calls}")
    return bad


def _w(text):
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8-sig") as f:
        f.write(text)
    return Path(f.name)


def main():
    bad = 0
    for title, author, cands, want, note in CASES:
        got = judge(title, author, cands)
        if want == "matched_live":
            ok = got["status"] == "matched" and "Live" in got["c"]["name"]
        else:
            ok = got["status"] == want
        if want == "matched" and ok:
            ok = "Live" not in got["c"]["name"]
        bad += not ok
        print(f"{'OK ' if ok else 'NG '} {note}: {got['status']} {got['reason']}")
    print("  動画名から取った曲名の候補:", title_parts("架空ユニット - 晴れの日 (MUSIC VIDEO)"))

    bad += test_fallback()

    # Takeout の形式を読めるか
    lib = "動画 ID,Song Title,Album Title,Artist Name 1,Artist Name 2\nEEE,星の観測,アルバム,架空バンド,架空ボーカル\n"
    items = read_takeout_csv(_w(lib))
    ok = [(i["video_id"], i["title"], i["artists"]) for i in items] == [("EEE", "星の観測", ["架空バンド", "架空ボーカル"])]
    bad += not ok
    print(f"{'OK ' if ok else 'NG '} Takeout 音楽ライブラリの曲: {[(i['video_id'], i['title']) for i in items]}")
    new = "Video ID,Playlist Video Creation Timestamp\nAAA,2025-01-02T00:00:00+00:00\nBBB,2024-05-01T00:00:00+00:00\n"
    old = ("Playlist ID,Channel ID,Time Created,Time Updated,Title,Description,Visibility\n"
           "LL,UC,2020,2026,Liked videos,,Private\n\nVideo ID,Time Added\nCCC,2023-01-01 00:00:00 UTC\n")
    jp = "動画 ID,再生リストの動画の作成タイムスタンプ\nDDD,2026-01-01T00:00:00+00:00\n"
    for label, text, want_ids in [("再生リスト（新しい形式）", new, ["AAA", "BBB"]),
                                  ("再生リスト（古い形式）", old, ["CCC"]),
                                  ("再生リスト（日本語の列名）", jp, ["DDD"])]:
        items = read_takeout_csv(_w(text))
        ids = [i["video_id"] for i in items]
        has_ts = all(i["liked_at"] for i in items)
        ok = ids == want_ids and has_ts
        bad += not ok
        print(f"{'OK ' if ok else 'NG '} Takeout {label}: {ids} 日時あり={has_ts}")
    print("全部OK" if bad == 0 else f"NG {bad}件")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
