# Tech Checker 開発前提

Tech Checker は、Discord にライブ配信の URL を入力すると、視聴者向けに提供されている映像を調べ、設定した品質基準を満たすかを返すツール。初期対応は YouTube Live、Twitch、Steam のライブ配信。配信ストリームの取得には Streamlink の Python API を使う。

## Discord での使い方

`/techcheck check` は必須の文字列引数 `url` を 1 つ受け取る。

- Twitch の例は `/techcheck check url:https://www.twitch.tv/example`。
- YouTube Live の例は `/techcheck check url:https://www.youtube.com/watch?v=VIDEO_ID`。初期対応案として `youtu.be` の短縮 URL も受け付ける。YouTube の動画 URL はライブ配信中であることを確認する。
- Steam の候補は `https://steamcommunity.com/broadcast/watch/<SteamID>` と `https://steam.tv/<チャンネル>`。ログイン不要の配信を対象とし、受け付ける URL 形式は実配信で確認する。[Streamlink の Steam プラグイン](https://streamlink.github.io/plugins.html#steam)

新しい配信サービスは要件が出た時点で追加する。サービスごとの対応 URL と配信取得の処理を、共通の計測・判定処理から分けておく。

Bot は計測開始時に遅延応答（defer）を返し、完了時に元の応答を結果で更新する。Discord の初回応答期限は 3 秒。Streamlink とメディア解析は Bot のイベントループをブロックしない形で実行し、計測全体にはタイムアウトを設ける。[Discord の応答仕様](https://docs.discord.com/developers/interactions/receiving-and-responding)

`/techcheck` の実行先は Discord のコマンド権限で管理する。判定結果はコマンドを実行したチャンネルに公開し、そのチャンネルを閲覧できるメンバーが確認できるようにする。結果には配信 URL、選択した画質、計測時刻、判定、各項目の取得値と閾値を表示する。判定できなかった場合はその理由を表示する。

チャンネルと配下のスレッドへの適用方法は [README の Discord 側での設定](../README.md#discord-側で実行チャンネルを絞る) を参照する。

## 配信前チェックの業務ルール

| 現在の状態 | 入力、または判定 | 次の状態と案内 |
| --- | --- | --- |
| 開始前 | `/techcheck start url:…` | ゲーム開始待ち。本番どおりにプレイし、開始したら `/techcheck monitor` を入力するよう案内する。 |
| ゲーム開始待ち | `/techcheck monitor` | 計測中。長さ `measurement.window.seconds` 秒の窓を連続で `measurement.window.count` 回計測する。 |
| 計測中 | 各窓の測定値の算術平均が閾値以下 | CPU 報告待ち。モニタ確認の合格を通知し、配信者に PC の CPU 使用率を報告してもらう。 |
| 計測中 | 平均が閾値を超える、または計測に失敗 | ゲーム開始待ちに戻り、再計測を案内する。 |
| CPU 報告待ち | `/techcheck cpu percent:42.5` のように報告し、使用率が閾値以下 | 完了。「techcheck終了です。お疲れさまでした」と通知する。 |
| CPU 報告待ち | 報告値が閾値を超える | CPU 報告待ちのまま、調整後の再報告を案内する。 |

ゲーム開始待ち、計測中、CPU 報告待ちでは、実行者が同じチャンネルまたはスレッドで `/techcheck cancel` を使える。開始前の状態に戻し、赤い強調枠で中断と結果未確定を通知する。進行中の計測窓の結果は破棄し、以後の窓は開始しない。

CPU は 0〜100 の百分率で受け付ける。測定項目・データ取得方法・モニタと CPU の閾値は今後決定する。設定されていない判定は合格扱いにしない。進行状態はチャンネルまたはスレッドと実行者の組で区別し、Bot の再起動で消える。

計測窓は `src/app/config/config.yml` の `measurement.window` で設定する。既定値は 60 秒を 3 回で、どちらにも正の整数を指定する。

配信前チェックは開始時の配信 URL を実行者とチャンネルの組に保存し、計測時に品質計測へ渡す。Streamlink は `app/measurement/` 内で対応する配信サービスを解決し、同じストリームから各窓を順に読み取る。媒体データから 1 窓分の品質値を返す解析処理は `MeasureQualityWindow` として差し込む。窓の長さ・回数、反復、平均、品質の閾値判定は `app/measurement/` が扱う。

## 初期版の計測範囲案

対象は検査を実行した時点でライブ配信中かつ、認証なしで視聴できる配信。Bot の実行環境から取得できる画質候補のうち、Streamlink の `best` が選ぶ候補を 1 つ調べる。この結果で評価できるのは選択した視聴者向け映像の品質で、配信者の送出設定や視聴者ごとの回線状態を評価するには別の計測が必要になる。アーカイブ、配信予定、限定公開、継続監視は初期版の対象外とする。

| 測定候補 | 値の取得方法 | 基準の表現 |
| --- | --- | --- |
| 画質（解像度） | 選択した映像トラックから幅と高さを取得する | 最小幅・最小高さ（px） |
| 映像ビットレート | 一定区間に含まれる映像パケットのサイズの合計をビットに換算し、メディア上の区間長で割って平均値を算出する | 最小平均映像ビットレート（kbps） |
| 音声ビットレート | 選択した音声トラックのパケットサイズを同様に集計し、一定区間の平均値を算出する | 平均音声ビットレート（kbps）。判定への採用は未決定 |
| フレームレート（実効値） | 選択した映像トラックについて、観測区間内のフレーム数をメディア上の区間長（秒）で割る | 最小実効 FPS |

Streamlink は URL から画質候補とストリームを取得する。候補名は結果の説明に使い、判定値には取得したメディアを解析した値を使う。解析には `ffprobe` の JSON 出力を使う案とし、対象の映像トラックとフレーム時刻の取り扱いは実配信の検証で確定する。FPS の判定値には観測区間の実効値を使う。公称 FPS を取得できる場合は参考情報として扱う。[Streamlink Python API](https://streamlink.github.io/api_guide/quickstart.html) · [Streamlink 対応プラグイン](https://streamlink.github.io/plugins.html) · [ffprobe の仕様](https://ffmpeg.org/ffprobe.html)

映像と音声のビットレートはトラック別に集計する。HLS マニフェストの帯域宣言値は参照情報として扱う。計測区間の長さと、データが十分に取得できたと判断する条件は実配信の検証で決める。音量・無音、映像の停止、遅延は計測条件を定義してから追加を検討する。

## 判定ルール案

- **合格** — 必須項目の値がすべて取得でき、各下限以上。
- **不合格** — 取得できた必須項目のうち、少なくとも 1 つが下限未満。
- **判定不能** — 下限未満の項目が確認されず、必須値の一部が欠けているか、計測を開始・完了できなかった。未配信、対象外 URL、取得失敗、タイムアウトなど、判別できた理由を表示する。取得失敗だけでオフラインと断定しない。

品質判定に使う数値閾値はリポジトリ直下の `docker-compose.yml` で指定し、環境変数として Bot コンテナに渡す。初期版では対応サービスすべてに共通の設定値を適用する。プラットフォーム別の基準が必要かは利用目的に合わせて決める。

## 実行環境

Python は 2026 年 12 月時点で最新の安定系列である CPython 3.15 を採用する。公式のサポート終了予定は 2031 年 10 月。Discord ライブラリには `discord.py` を使う。[Python のバージョン別サポート状況](https://devguide.python.org/versions/) · [discord.py 公式ドキュメント](https://discordpy.readthedocs.io/en/stable/intro.html)

Discord Bot、Streamlink による配信取得、`ffprobe` による計測は Docker コンテナ内で実行する。Python の依存ライブラリと `ffprobe` はコンテナイメージに含める。コンテナの起動は Docker Compose で管理する。

`docker-compose.yml` は `src/` をビルドコンテキストとし、`src/Dockerfile` を使う。Python アプリケーションのコードは `src/app/` に置く。

設定キーの例はリポジトリ直下の `.env_template` で管理する。メンテナーはこれをもとに `.env` を作成し、Discord Bot のトークンを `DISCORD_API_KEY` に設定する。Docker Compose はこの値を同名の環境変数として Bot コンテナに渡す。`.env` は Git の追跡対象から除外する。

Python の直接依存は `src/pyproject.toml` で宣言し、間接依存を含むバージョンと配布物の SHA-256 は `src/uv.lock` で管理する。Docker ビルドでは `uv export --locked` で書き出し、`uv pip sync --require-hashes --only-binary :all:` で、登録済みのハッシュと一致する wheel のみをインストールする。依存の更新時は `src/` で `uv lock --upgrade-package <パッケージ名>` を実行し、ロックの差分を確認する。

Dockerfile の Python と uv のイメージはダイジェストで固定する。FFmpeg は Debian Snapshot の trixie と trixie-security から取得する。署名付き InRelease の SHA-256 と FFmpeg のパッケージバージョンを Dockerfile で固定する。APT は署名とパッケージハッシュを検証する。更新時はスナップショット日時・ハッシュ・バージョンを合わせて更新する。

uv と依存定義ファイルはビルドステージで使う。実行イメージには、同じ Python ベースイメージ上で作成した仮想環境と `src/app/` のアプリコードをコピーし、`/opt/venv/bin/python` で起動する。

## 実装の進め方

1. **取得の検証** — Discord 連携に先立ち、YouTube Live、Twitch、Steam の実配信を各 1 本以上使って、URL の解決、画質候補の取得、メディアの解析を確認する。Python 3.15 の Docker 環境で使用した依存バージョンと取得できる値を記録する。
2. **判定の実装** — URL 検証、ストリーム取得、メディア解析、閾値判定を分ける。閾値判定は Discord やネットワークから独立させ、閾値ちょうど、閾値未満、値の欠損をテストする。
3. **Discord 連携** — `/techcheck` に接続し、入力から結果表示まで確認する。外部サービスに接続する前に HTTPS の対応ホストと URL 形式を検証し、同時実行数とタイムアウトで計測負荷を制限する。

初期版の完了条件は、YouTube Live、Twitch、Steam の公開ライブを Discord からそれぞれ検査でき、取得値と基準を確認できること。対象外 URL、未配信、取得失敗、タイムアウトで品質不合格と誤表示しないことも確認する。

## 実装前に決めること

- 画質（解像度）、映像ビットレート、音声ビットレート、実効 FPS のうち必須判定に使う項目。閾値の環境変数名と、ビットレートおよび実効 FPS の計測区間の長さ。
- 対応する URL 形式。
- 計測タイムアウトと同時実行上限。
