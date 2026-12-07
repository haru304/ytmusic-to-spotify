"""Windowsのタスクスケジューラから migrate を動かすための入口。

画面が無いので、出力を output/自動実行ログ.txt に追記する。
Spotifyの1日の上限で止まっても、次の日の同じ時刻にまた動いて続きから再開する。
登録のしかたは README.md の「1日の上限で止まったら、翌日に自動で再開する」を参照。
"""
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG = HERE / "output" / "自動実行ログ.txt"

sys.path.insert(0, str(HERE))


def main() -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8", buffering=1) as f:
        sys.stdout = sys.stderr = f
        print(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 自動実行の開始 =====")
        try:
            import migrate
            sys.argv = ["migrate.py", "migrate"]
            migrate.main()
        except SystemExit as e:
            print(f"止まりました: {e}")
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            print(f"エラーで止まりました: {e}")
        print(f"===== {time.strftime('%Y-%m-%d %H:%M:%S')} 自動実行の終わり =====")


if __name__ == "__main__":
    main()
