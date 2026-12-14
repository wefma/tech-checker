# Tech Checker

![何か確認している人](./docs/image/techcheck.webp)

Tech Checker は、Discord の `/techcheck` でライブ配信 URL を受け取り、配信品質を確認するための Bot です。現在は配信データを受信し、映像・音声のビットレートを計測します。配信前チェックは `/techcheck start` で案内言語を選び、`/techcheck monitor url:https://…` で配信 URL を指定して計測を始めます。チェックの進行は仮実装です。手順は [業務ルール](.agents/requirements.md#配信前チェックの業務ルール) に記載しています。コマンドの説明と応答は日本語・英語を併記します。

## 起動

1. [Discord Developer Portal](https://discord.com/developers/applications) でアプリと Bot を用意し、`bot` と `applications.commands` のスコープで対象サーバーにインストールします。
2. `.env_template` を `.env` にコピーし、`DISCORD_API_KEY` に Bot トークンを設定します。
3. リポジトリのルートで起動します。

   ```sh
   git submodule update --init -- src/vendor/ffmpeg
   docker compose up --build -d
   ```

4. Discord で実行チャンネルを設定し、`/techcheck check url:https://www.twitch.tv/example` を実行します。

`/techcheck help` で使い方を確認できます。`monitor` と `check` の URL 引数 には `https://` で始まる配信 URL を指定します。

## Discord 側で実行チャンネルを絞る

`/techcheck` の実行先は Discord サーバーのコマンド権限で管理します。

1. **サーバー設定 → 連携サービス（Integrations）** を開き、Tech Checker 用にインストールしたアプリを選びます。
2. `/techcheck` の権限設定で、**すべてのチャンネル（All Channels）** を拒否し、利用を許可する親チャンネルを追加します。
3. 管理者権限のないアカウントで、許可したチャンネルと配下のスレッドにコマンドが表示され、対象外のチャンネルでは表示されないことを確認します。

親チャンネルのコマンド権限は配下のスレッドにも適用されます。Discord の管理者権限を持つメンバーは全コマンドを実行できます。 [Discord のコマンド権限仕様](https://docs.discord.com/developers/interactions/application-commands#permissions)

## アプリ設定

[src/app/config/config.yml](src/app/config/config.yml) の `measurement.window` で、計測窓の秒数と回数を指定できます。既定値は 60 秒を 3 回です。映像と音声の平均ビットレートの閾値は、それぞれ `measurement.video.bitrate.threshold_kbps` と `measurement.audio.bitrate.threshold_kbps` で設定できます。`measurement.allowed_hostnames` には受け付けるホスト名を小文字で列挙します。URL のホスト名と完全一致で照合するため、`www` 付きも許可する場合は別途追加します。同じファイルの `messages.commands` でコマンドや引数の説明を、`messages.responses` で Bot の応答文を編集できます。各文言には `ja-JP` と `en_US` があります。応答文言に `embed_color: "#D32F2F"` を指定すると、色付きの強調枠で表示します。Docker Compose で動かしている場合は、編集後に `docker compose up --build -d` で反映します。設定は [JSON Schema](src/app/config/config-schema.json) で定義し、push と pull request 時に GitHub Actions で検証します。
