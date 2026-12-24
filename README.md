# m6fan

Mac mini (M6) 用のファン制御。GPU と CPU の高いほうの温度を見て、macOS が性能を落とす前にファンを上げ、涼しくなったらファンを macOS に返します。TUI で様子を見てモードを切り替えられ、10秒ごとの軽いログ（JSONL）を Claude などの AI が読んで設定の改善に使えます。

Python 3.9 以上の標準ライブラリだけで動きます（ctypes で IOKit を直接呼ぶ）。

## まだ確かめていないこと

M6 の SMC でファンの回転数を外から書き換えられるかは、実機で確かめるまで分かりません。キーの名前（`F0Md` `F0Tg` など）は M1〜M4 と Linux の Apple Silicon 用ドライバーに合わせた推測です。GPU 温度センサーの名前もチップごとに違います。なので順番は次のとおりです。

1. `python3 -m m6fan probe` … 読むだけ。ファン・温度センサー・SMC のキーを一覧し、JSON に保存
2. `python3 -m m6fan probe --watch 120` … 読むだけ。GPU に負荷をかけながら回すと、上がったセンサー（＝GPU のセンサー候補）が分かる
3. `sudo python3 -m m6fan probe --write-test` … ファンを一度だけ中くらいの回転数に20秒固定し、ついてくるか見て、macOS に戻す。`md` がだめなら `ftst` 方式も試す
4. 結果に合わせて `gpu_sensors` と `write_method` を決め、まず `--monitor-only` で常駐（ログだけ）、問題なければ書き込みを有効に

途中で止まってファンが固定されたままになったら `sudo python3 -m m6fan probe --restore`（再起動でも macOS の自動に戻ります）。

## 使い方

```sh
python3 -m m6fan tui                 # デーモンがいなければ読むだけで表示
python3 -m m6fan status              # 状態を JSON で
python3 -m m6fan mode max            # 30分だけ最大（manual RPM も可）
python3 -m m6fan report --hours 24   # ログの要約と改善のヒント（--json で AI 向け）
python3 -m m6fan tui --fake          # どの PC でも見た目を試せる模擬モード
```

TUI のキー: `c` 曲線 / `a` macOS に任せる / `x` 最大 / `m` 手動（`+` `-` で200rpmずつ）/ `q` 終了

## 常駐（nix-darwin）

```nix
# flake の inputs に m6fan を足し、
imports = [ inputs.m6fan.darwinModules.default ];
services.m6fan = {
  enable = true;
  monitorOnly = true;        # 書き込み試験が通るまではログだけ
};
```

設定は `~/.config/m6fan/config.json`（XDG Base Directory に準拠）に、既定から変えたい項目だけを書く。ファイルがなければすべて既定値で動く。書き方と反映の仕方は `docs/CONFIG.md`。

nix を使わない場合は `launchd/local.m6fan.plist` を参照。

## 安全のための作り

- 涼しいときは何もしない（ファンは macOS のまま）。熱いときだけ回転数を上げる方向にしか動かさない。
- センサーが読めない・処理で例外・終了（SIGTERM）・起動時は、必ずファンを macOS に返す。
- `emergency_c`（95°C）以上はどのモードでも最大回転。手動と最大は30分で曲線に戻る。
- 書き込みが3回続けて失敗したら監視だけに切り替える。

## ファイル

- `m6fan/macio.py` SMC・IOHID 温度・熱の状態（ctypes）
- `m6fan/probe.py` 確認用ツール（`dist/m6fan_probe.py` はこれ1つで動く版）
- `m6fan/control.py` 判断のロジック（入出力なし、テストあり）
- `m6fan/daemon.py` 常駐本体、Unix ソケット、ログ
- `m6fan/tui.py` / `m6fan/report.py`
- `docs/LOGS.md` ログの形 / `docs/CONFIG.md` 設定 / `AGENTS.md` AI 向けの手引き

テスト: `python3 -m unittest discover tests`（模擬ハードウェアで動くので Mac でなくても可）
