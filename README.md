# シネマバイブ by Urushihara（v1.0.0） / CinemaVibe

映画の音声を事前に解析して「振動の台本」を自動で作り、映画の再生とぴったり同期させて
**bHaptics TactSuit Pro（前 16・背中 16 の計 32 モーター）**、**TactSleeve（左右の前腕 各 3 個）**、
**Tactosy for Feet（左右の足 各 3 個）** を震わせるアプリです。

- **完全無料・ローカル動作**: 有料 API・課金要素・クラウド・Claude API は一切入っていません。
- **Mac / Windows 共通の 1 本のアプリ**: 画面・解析・台本・再生はすべて共通で、OS で変わるのは「振動の送り方」だけです。
- **台本（JSON）は Mac / Windows / Android 共通**: Mac で作った台本を Windows でも Android タブレットでも再生できます。
- **持っていない・繋がっていない機器への指示は無視**します（ベストだけでも、腕・足を足しても動きます）。

> ⚠️ **実験的な実装・公式保証外の部分について（重要）**
> 次の部分は bHaptics 公式の仕様とは違う動きをする **実験的な実装** で、**bHaptics 社の公式保証外** です。
> ファームウェア更新などで動かなくなる可能性があり、bHaptics 社のサポートも受けられません。自己責任でお使いください。
>
> - **BLE 直接送信**（Mac / Windows / Android の予備ルート）: 公式 Player を通さず、パソコンやタブレット内蔵の Bluetooth で
>   スーツに直接送ります（ドングル不要）。有志が解析・公開している通信の決まりごと
>   （[bhaptics-linux](https://github.com/MutenCath/bhaptics-linux)、[SenseShift](https://github.com/senseshift/senseshift-firmware) 等）を参考に
>   UUID とデータの詰め方だけを独自に実装しています（コードの流用はしていません）。**ベストのみ対応**です。
> - **bHaptics Player 旧 WebSocket**（Windows の予備ルート）: 旧版 Player が持っていた受け口を使います。新しい Player では使えないことがあります。
>
> 本筋は **bHaptics 公式 SDK ＋ bHaptics Player** 経由です（下の「振動の送り方」）。

---

## 全体の形

```
 映画（mp4/mkv/mov/avi・ISO）──(ffmpeg で音声を取り出し・解析)──▶ 振動台本 (.cinemavibe.json)
                                                                      │  ← Mac/Windows/Android 共通
 ┌─────────── 再生する機械（Mac が本筋 / Windows / Android タブレット）──┴─────────┐
 │  映画プレーヤー（再生位置 = 唯一の時計）── 映像 ──▶ 画面・TV・Vision Pro        │
 │      ▼                                                                        │
 │  振動ループ: 「いま何秒目?」→ 台本 × スライダー → 各モーターの強さ              │
 │      ├─ Mac    : 公式 Swift SDK ＋ Mac 版 bHaptics Player（本筋）              │
 │      ├─ Windows: 公式 Python SDK ＋ bHaptics Player（本筋）                    │
 │      ├─ Android: 公式 Android SDK ＋ bHaptics Player for Android（本筋）        │
 │      └─ 予備   : BLE 直接（実験的・公式保証外・ベストのみ）                      │
 └──────────────────────────────────────────────────────────────────────────────┘
```

振動は「映画プレーヤーの再生位置」を時計にして、毎回その時刻の台本から計算して送ります。
そのため **一時停止・再開・シークをしても振動は映像に自動で付いてきます。**

### 振動の送り方（経路）

| 経路 | 対応 OS | 機器 | 位置づけ |
|---|---|---|---|
| 公式 Swift SDK ＋ Mac 版 bHaptics Player | Mac（macOS 13 以上） | ベスト・腕・足 | **Mac の本筋** |
| 公式 Python SDK ＋ bHaptics Player | Windows（Mac でも可） | ベスト・腕・足 | **Windows の本筋** |
| bHaptics Player 旧 WebSocket | Windows | ベスト・腕・足 | 予備（旧版 Player 用） |
| BLE 直接 | Mac / Windows / Android | **ベストのみ** | 予備（**実験的・公式保証外**） |
| 公式 Android SDK ＋ bHaptics Player for Android | Android | ベスト・腕・足 | Android 版の本筋 |

「自動」を選ぶと、Mac は Swift SDK → Python SDK → BLE 直接、Windows は Python SDK → 旧 WebSocket の順に試します。
全部だめだった時は、それぞれの理由を全文で表示します。

### 機器とモーター番号（配置データ `layout.json`）

| デバイス名（台本） | 機器 | モーター |
|---|---|---|
| `vest` | TactSuit Pro | 32 個: 前面 0〜15・背面 16〜31（各 4 列 × 4 段、左上から右へ、上の段から下へ） |
| `arm_l` / `arm_r` | TactSleeve 左 / 右 | 各 3 個（0〜2） |
| `foot_l` / `foot_r` | Tactosy for Feet 左 / 右 | 各 3 個（0〜2、足裏） |

```
   前面 (0〜15)         背面 (16〜31)
   0   1   2   3       16  17  18  19
   4   5   6   7       20  21  22  23
   8   9  10  11       24  25  26  27
  12  13  14  15       28  29  30  31
```

各モーターには「胸」「腹の下部」「背中上部」「肩」「左腕」「足裏」などの部位名が付いていて、パターン集は部位名で書きます。
公式 SDK に送る時の番号（`sdk.index`）と BLE 直接の通信スロット（`ble_slot`）の対応も `layout.json` にあり、
実機で場所がずれていたらこのファイルを直すだけで合わせられます（アプリの作り直しは不要）。

### 台本（JSON）の形式（バージョン 2）

```json
{
  "format": "cinemavibe-script", "version": 2, "app": "1.0.0",
  "movie": {"file": "movie.mkv", "duration": 7200.0, "content_id": "…", "iso_title": null},
  "layout": {"id": "tactsuit-pro-32+sleeve+feet-v1", "motors": {"vest": 32, "arm_l": 3, "arm_r": 3, "foot_l": 3, "foot_r": 3}},
  "patterns_version": "2026.12.03-1", "preset": "horror", "seed": 12345,
  "events": [
    {"id": 1, "device": "vest",   "motor": 20, "start": 12.345, "duration": 0.26, "intensity": 85, "type": "low",  "region": "背中下部", "scene": 3, "pattern": "explosion_normal"},
    {"id": 2, "device": "foot_l", "motor": 1,  "start": 12.345, "duration": 0.30, "intensity": 70, "type": "low",  "region": "足裏"},
    {"id": 3, "device": "vest",   "motor": 30, "start": 12.345, "duration": 0.30, "intensity": 40, "type": "low",  "if_missing": ["foot_l", "foot_r"]}
  ]
}
```

- `device` デバイス種別 / `motor` そのデバイス内の番号 / `start` 開始（秒） / `duration` 長さ（秒） / `intensity` 強さ 0〜100 / `type` low・peak・sustain
- `if_missing`（任意）: そこに書いた機器が **繋がっていない時だけ** 鳴らす代わりの振動（例: 足が無い時は背中の下で代用）。
- 強さは **基準値** です。スライダー（低音の効き・ピークの効き・全体）は再生時に掛け算するので、台本の作り直しは不要です。
- 旧形式（バージョン 1、40 モーター前提）の台本も読み込めます（32 個の配置へ自動で読み替え、ログに記録）。

---

## データフォルダ（アプリの外に置く設定）

初回起動時に **`~/CinemaVibe/data/`**（Windows は `C:\Users\<名前>\CinemaVibe\data\`）を作ります。
場所は環境変数 `CINEMAVIBE_DATA` で変えられます。アプリの「鑑賞後・データ」タブの「データフォルダを開く」からも開けます。

| ファイル | 中身 |
|---|---|
| `patterns.json` | **共通のシーンパターン集**（60 種）。音の特徴 → 体のどこをどう震わせるか。アプリと別なので自由に足せる・直せる |
| `presets.json` | ジャンル別プリセット（汎用・SF・戦争映画・ゾンビ・ホラー・怪獣・ライブ・ブレードランナー・ジュラシック・パーク・エクソシスト） |
| `layout.json` | 機器とモーターの配置・部位名・SDK 番号・BLE スロット |
| `consultations.json` | 相談記録（映画ごと） |
| `preferences.json` | 好みの記録（スライダー・ズレ直し・黒帯拡大など映画ごと、鑑賞後の「強く／弱く」） |
| `decisions.json` | 判定記録（どの場面をどのパターンと判定したか、当たり／外れ） |
| `settings.json` | bHaptics の appId / apiKey など（**利用者のパソコンの中だけ**。リポジトリには入りません） |
| `library/` | 作った台本（2 回目以降は解析なしで再生） |
| `logs/` | ログ |

- ファイルは **使うたびに読み直す** ので、アプリを開いたまま編集して「台本を作る」を押せば反映されます。
- JSON の書き間違いは「どのファイルの何行目・何文字目か」をエラー窓に出します。
- アプリを新しくしても、データフォルダの中身は上書きしません（初回だけ初期値をコピー）。

### パターンの例

| グループ | パターン（一部） |
|---|---|
| 共通 | 爆発（大・中）、銃声（単発・連射）、雨、ノック、ゆっくり近づく足音、地鳴り |
| 腕 | ライトセーバーを腕で受ける、銃の反動、ブロック、腕に当たる雨、ブラスター |
| 足 | 足裏の足音、爆発の床の衝撃、足元から近づく、水たまり |
| 映画別 | ジュラシック・パーク（T-REX の足音・水の波紋）、エクソシスト、ゾンビ（群れ・噛みつき）、ブレードランナー |
| ホラー | 静寂は振動ゼロ／ごく弱い背中の気配、驚かしは胸に強く |

**ホラーの原則**: 怖い場面では「振動ゼロの時間」を必ず作り、その後の驚かし（ジャンプスケア）との落差を最大にします
（驚かしの直前 1.5 秒は無振動、長く続く音は 35% に抑える。ホラー・ゾンビ・エクソシストのプリセットで有効）。
ホラーのプリセットでは、静かな場面で背中がごく弱く不規則に震え（気配）、突然の大きな音で胸を強く打ちます。

> 場面の判定は音の特徴（低音の量・鋭さ・長さ・間隔・音量の急な跳ね上がり）による **推定** で、機械学習ではありません。
> 外れることがあるので、「台本の手直し」と鑑賞後の記録（当たり／外れ）で詰めていく作りです。
> スポーツ中継と Vision Pro 単体アプリは対象外です。

---

## インストール（デスクトップにアプリを置く）

アプリはそれぞれの OS 上で組み立てます（Mac 用は Mac で、Windows 用は Windows で）。
どちらも **Python 3.10 以上**（無料）が必要です。ffmpeg はアプリに同梱されるので別途インストール不要です。

### Mac（macOS 13 以上・本筋）

1. Xcode のコマンドラインツール（無料）を入れる: ターミナルで `xcode-select --install`
   （公式 Swift SDK の橋渡し `CinemaVibeBridge` を組み立てるのに使います）
2. Python を確認（無ければ [python.org](https://www.python.org/downloads/) から）: `python3 --version`
3. Mac 版 **bHaptics Player** を入れ、スーツ・腕・足をペアリングしておく。
4. このリポジトリをダウンロード・展開し、そのフォルダで:
   ```bash
   bash scripts/build_mac.sh
   ```
5. デスクトップに **CinemaVibe.app** ができます（画面の名前は「シネマバイブ by Urushihara v1.0.0」）。
6. 初回「Bluetooth の使用を許可しますか？」と出たら **許可**（BLE 直接ルートを使う時に必要）。
7. 開けないと言われたら、アプリを右クリック →「開く」。

### Windows

1. [Python](https://www.python.org/downloads/) をインストール（「Add python.exe to PATH」にチェック）。
2. [bHaptics Player](https://www.bhaptics.com/software/player/) を入れ、機器を接続しておく。
3. このリポジトリを展開したフォルダで PowerShell を開き:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
   ```
4. デスクトップに **「シネマバイブ」** のショートカットができます。

### bHaptics の appId / apiKey

公式 SDK は bHaptics 開発者サイト（[developer.bhaptics.com](https://developer.bhaptics.com/)、無料）で発行する appId / apiKey を使います。
アプリの「振動スーツ」タブ → 「SDK の設定」で入力すると、データフォルダの `settings.json` に保存されます（リポジトリには入りません）。
空のままで動くかは未確認です。動かない時はエラー窓の全文で確認してください。

### ソースからそのまま動かす（開発用）

```bash
pip install -r requirements.txt
python run.py            # または python run.py 映画.mkv
python -m pytest -q tests
```

---

## 使い方（Mac / Windows）

1. **映画を開く** で mp4 / mkv / mov / avi、または **ISO（DVD・Blu-ray）** を選ぶ。
2. **相談記録を付ける**: Muse との相談（アプリの外）の結果を記録します。
   相談記録が無い映画は台本を作れません（決まった条件は共通のパターン集 `patterns.json` に足します）。
3. **台本を作る**: 音声を解析して台本を作ります（2 時間の映画で数分）。作った台本はライブラリに保存され、次からは解析なしで再生できます。
4. 「振動スーツ」タブで経路を選んで **接続** → **テスト振動**（胸 → 腹の下部 → 背中 → 左腕 → 右腕 → 左足 → 右足、無い機器は飛ばす）。
5. **▶ 再生**。「振動あり」のチェックを外すと **再生だけ**（振動なし）になります。
6. 気になる場面は **台本の手直し** で、場面ごとに「強くする／弱くする／消す」。
7. 見終わったら「鑑賞後・データ」タブで **感想・修正**（強く／弱く、判定の当たり／外れ）を記録 → 次の変換から反映されます。

| キー | 動作 |
|---|---|
| スペース | 再生 / 一時停止 |
| ← / → | 5 秒戻る / 進む |
| `[` / `]` | ズレ直し −0.1 秒 / +0.1 秒 |
| F / Esc | 全画面 / 戻る（映像のダブルクリックでも全画面） |
| L | ログ窓 |

- **ズレ直し**: 振動が映像より遅れて感じるなら「−0.1 秒」、先に来るなら「+0.1 秒」。値は映画ごとに保存されます。
- **エラーが出たとき**: 窓に全文が出ます。「**全文をコピー**」を押してそのまま相談・報告に貼れます。**ログ窓** も全文コピー・保存できます。

### 映像・音声・字幕

- **2D / 3D の自動判別**: ファイルの立体情報・ファイル名（`HSBS`・`SBS`・`TAB`・`OU` など）・縦横比から判別し、2D は 2D、3D は 3D のまま再生します。
  3D Converter が出力した SBS（左右）・TAB（上下）にも対応。3D に対応しない画面では「左目だけ（2D）」表示も選べます。
- **ISO（DVD / Blu-ray）**: メニューは再現せず、本編（DVD は一番長いタイトル、Blu-ray は一番長いプレイリスト）を直接解析・再生します。
  タイトルは選び直せます。**コピーガード（暗号化）された ISO は開けません**（エラーで知らせます）。
- **音声・字幕が複数ある場合**: 既定は **元の言語の音声 ＋ 日本語字幕**。画面で切り替えられ、外部の SRT 字幕も読み込めます。
- **黒帯を消す拡大表示**: 映画ごとに選べて保存されます。映像に焼き込まれた字幕は切れることがあるので、その旨を表示します。
  外部・内蔵の文字字幕は常に画面の内側の安全な位置に描き直すので切れません。

### Vision Pro で見る

Vision Pro 用のアプリは作りません。**Mac 仮想ディスプレイ**（Vision Pro で Mac の画面を表示する機能）で、Mac 版の画面をそのまま大画面で見ます。
Vision Pro 側のプレーヤーで流したい時は、「外部プレーヤーと合わせる」で Mac は振動の時計だけを進め、3 秒カウントで再生を合わせます（±0.1 秒 / ±1 秒で微調整）。

---

## Android タブレット版（追加のプレイヤー）

Mac で作った台本（JSON）をそのまま使い、タブレットで動画を再生しながら振動を同期させるアプリです（`android/`）。
台本づくり（音声の解析）は Mac / Windows 版で行います。Mac が本筋で、Android は追加のプレイヤーです。

- 振動は **bHaptics 公式 Android SDK** で送ります。公式 SDK は、タブレットに入れた **bHaptics Player（Android 版・公式・無料）** を通して
  タブレット内蔵の Bluetooth でスーツに送る仕組みです（ドングル不要）。接続はこのアプリの「接続」ボタンから始め、
  「機器を探す（Player）」で Player のペアリングも呼び出せます。
- Player を入れずにこのアプリだけで繋ぐ **BLE 直接** も選べますが、**実験的・公式保証外・ベストのみ** です。
- できること: 動画を選ぶ・台本を選ぶ・外部字幕（SRT）・音声の切替・全画面・3 本のスライダー・ズレ直し ±0.1 秒・振動あり／なし・
  テスト振動・ログ窓（全文コピー）・エラーの全文表示とコピー・前回の動画と台本を自動で開く。動画と台本の長さが違えば知らせます。
- 再生できる形式はタブレットに依存します（mp4 = H.264/H.265 + AAC が確実）。**ISO は Android 版では開けません**。

### Android 版のビルド

1. [Android Studio](https://developer.android.com/studio)（無料）を入れる。
2. 公式 SDK（`bhaptics_manager.aar`）を取得: `bash scripts/fetch_bhaptics_android_sdk.sh`
   （bHaptics 社の配布物なのでリポジトリには入れていません。取得できない時は [tact-android](https://github.com/bhaptics/tact-android) の `libs/` から
   `android/app/libs/` に手で置く。無くてもビルドはでき、その場合は BLE 直接ルートだけ使えます）
3. Android Studio で `android/` フォルダを開き、タブレットを USB で繋いで ▶ 実行（または `gradle assembleDebug`）。
4. タブレットに **bHaptics Player**（Google Play）を入れ、スーツをペアリング。アプリの「設定」で appId / apiKey を入力。

GitHub Actions（`build.yml`）を手動実行すると、Mac 版・Windows 版の zip と Android の APK も作られます。

---

## 実機での検証手順

### 0. テスト映画で（スーツなしでも可）

```bash
python tests/make_sample.py sample_action.mp4
```

| 時刻 | 音 | 期待する振動 |
|---|---|---|
| 3.0 秒 | 爆発（ドーン） | **背中の下部と腹の下部** が強く短く（足があれば足裏も） |
| 6.0 / 6.5 / 7.0 秒 | 銃声（バン×3） | **胸** が鋭く一瞬 ×3 |
| 10〜18 秒 | 雨（サー） | **全体** が弱く長く |

1. アプリで `sample_action.mp4` を開き、相談記録を付けて「台本を作る」。
2. 画面右のベスト・腕・足の図が、上の表どおりの場所・時刻で光ることを確認（スーツなしでも確認できます）。
3. 自動テスト: `python -m pytest -q tests` がすべて成功すること。

### 1. 実機: 短い映画で爆発・銃声・同期ズレを確認

1. 爆発と銃撃がある **1〜3 分程度の短い場面**（手持ちの映画の一部で OK）を用意し、台本を作る。
2. スーツ（あれば腕・足も）を着て接続 →「テスト振動」で 胸 → 腹の下部 → 背中 → 左腕 → 右腕 → 左足 → 右足 の順に震えることを確認
   （場所が違う時は `layout.json` の `sdk.index` / `ble_slot` を直す）。
3. 再生して次を確認:
   - [ ] **爆発で背中（と腹の下部）が震える**（足があれば足裏にも床の衝撃）
   - [ ] **銃声で胸が震える**（爆発では胸は震えない）
   - [ ] 雨・環境音で全体が弱く震え続ける
   - [ ] **同期ズレが無い**: 銃声の「バン」、画面のマズルフラッシュ、胸の振動が同時に感じられる（ずれたら ±0.1 秒で合わせ、値をメモ）
   - [ ] 一時停止で振動もすぐ止まり、再開で一緒に再開する。巻き戻しても同じ場所・タイミングで震える
   - [ ] 「低音の効き」を 0% にすると爆発の振動が消え、銃声は残る（台本の作り直し不要）
   - [ ] 腕・足を外して再生しても、ベストだけで問題なく動く（外した機器への指示は無視される）
   - [ ] 「振動あり」を外すと、映像だけ再生される
4. ホラー映画（プリセット「ホラー」）で: 静かな場面で振動が止まる／背中にごく弱い気配がある → 驚かしで胸が強く鳴る、を確認。
5. 同じ台本を Windows と Android タブレットでも開き、同じ場所・タイミングで震えることを確認。
6. 3D の SBS ファイル、ISO（DVD / Blu-ray）、字幕付き mkv をそれぞれ開き、表示・音声・字幕の既定が正しいことを確認。

---

## 困ったとき

| 症状 | 確認すること |
|---|---|
| 接続できない（公式 SDK） | bHaptics Player が起動しているか / 機器が Player 上で接続済みか / appId・apiKey / エラー窓の全文 |
| CinemaVibeBridge が見つからない（Mac） | `xcode-select --install` の後に `bash scripts/build_mac.sh` を実行し直す。または「公式 Python SDK」ルートを選ぶ |
| TactSuit が見つからない（BLE 直接） | スーツの電源 / Player やスマホなど他の機器との接続を切る（同時に 1 台だけ）/ Bluetooth の許可 |
| 震える場所がずれる | データフォルダの `layout.json` の `sdk.index`（公式 SDK）・`ble_slot`（BLE 直接）を調整 |
| ISO が開けない | 暗号化（コピーガード）された ISO は非対応。暗号化されていない ISO か、mkv 等に変換したファイルを使う |
| 映像が再生できない | エラー全文をコピーして相談。mp4（H.264/AAC）は確実、mkv も多くの場合再生できます |
| パターン集を直したらエラー | エラー窓にファイル名・行・文字の位置が出ます。JSON の書き間違い（カンマ・括弧）を確認 |

## 分かっていないこと（実機・実環境で要確認）

この版は実機を使わずに仕上げています。次の点は実機で確かめてください。

- Mac の Swift 橋渡し（`mac-bridge/`）と Android 版は、開発環境で **コンパイルまでは確認できていません**（Swift / Android のビルド環境が無いため。
  Android 版の Kotlin は Android の標準部品に対する型チェックと、振動計算が Mac 版と一致することまで確認済み）。
- TactSuit Pro の公式 SDK でのモーター番号の並び（`layout.json` の `sdk.index`）。
- appId / apiKey が空でも公式 SDK が動くか。
- 公式 SDK の連続送信（約 60ms ごと）で振動が途切れず滑らかか（`settings.json` の `frame_ms` で調整可）。

## 構成

```
cinemavibe/
  app.py              起動
  analysis.py         音声の特徴 → 音の粒（低音・ピーク・持続・静寂・驚かし）
  scenes.py           粒 → 場面（連射・繰り返し・ピークの並び など）
  patterns.py         場面 → パターン集で照合 → 振動イベント
  generator.py        台本づくりの流れ（相談記録の確認・ライブラリ保存・判定記録）
  script_format.py    台本 JSON（Mac/Windows/Android 共通）
  playback.py         同期再生ループ（再生位置 = 時計）
  devices.py          機器・モーター・部位
  datastore.py        データフォルダ（アプリの外の JSON）
  records.py          相談記録・好みの記録・判定記録
  media/              ffmpeg・ISO（DVD/Blu-ray）・字幕・3D 判別
  senders/            ← OS で変わるのはここだけ
    swift_bridge.py   Mac: 公式 Swift SDK の橋渡し（mac-bridge/）
    sdk_python.py     公式 Python SDK
    player_ws.py      bHaptics Player 旧 WebSocket（予備）
    ble_direct.py     BLE 直接（実験的・公式保証外・ベストのみ）
  ui/                 画面（エラー窓・ログ窓・映像・台本の手直し・相談記録・鑑賞後）
  default_data/       パターン集・ジャンル・配置の初期値（初回にデータフォルダへコピー）
mac-bridge/           Swift: 公式 SDK（bhaptics-ios）→ Mac 版 Player
android/              Android タブレット版（Kotlin）
```

- 使用ライブラリはすべて無料: PySide6 (Qt)、numpy、imageio-ffmpeg (ffmpeg)、pycdlib、websocket-client、bleak、bhaptics-python（公式）。
- bHaptics の各 SDK は bHaptics 社の配布物で、利用条件は bHaptics の規約に従います。
- API キーやトークン類はリポジトリに含めていません（appId / apiKey は利用者の端末の中だけに保存）。
