# Claude Code への依頼: Mac mini (M6) で m6fan の確認（読むだけ）

## 目的
Mac mini (M6) で、m6fan がファンの回転数と温度センサーを読めるかを確かめ、GPU 温度のセンサー名を特定する。ファンへの書き込みはしない。

## してはいけないこと
- `sudo` を使うこと。SMC への書き込み（`--write-test`、`--restore`）
- launchd への登録、nix の設定の変更や適用、`/etc` の変更
- リポジトリの push

## 手順
1. `m6fan.bundle` を `~/Downloads` などに置いたうえで（場所が違えば探す）、
   `git clone ~/Downloads/m6fan.bundle ~/dev/m6fan && cd ~/dev/m6fan`。すでにあれば `git pull ~/Downloads/m6fan.bundle master`。
2. `python3 -m unittest discover tests` を実行する。失敗したらそこで止めて報告する。
3. `python3 -m m6fan probe` を実行する。出力と、できた `probe-read-*.json` の場所を控える。
4. GPU のセンサーを探す: `python3 -m m6fan probe --watch 120` を実行し、その間 GPU に負荷をかける。
   MLX が入っていれば別のターミナルで次を動かす（90秒で止まる）。入っていなければ、ユーザーに GPU を使う作業を2分ほどしてもらうよう頼む。
   ```sh
   python3 -c "import mlx.core as mx, time; a=mx.random.normal((4096,4096)); t=time.time()
   while time.time()-t<90: mx.eval(a@a)"
   ```
5. `python3 -m m6fan tui` を数秒開いて表示が崩れないか見て、`q` で閉じる（デーモンは動いていないので読むだけの表示になる）。

## 報告すること
- `sw_vers -productVersion`、`sysctl -n hw.model`、`python3 --version`
- テストの結果（件数）
- `probe` の出力そのまま（ファンのキーと値、Ftst の有無、GPU の HID センサー、Tg* キー）
- `--watch` の「sensors that rose most」の一覧そのまま
- エラーが出たら全文
- できた `probe-*.json` のパス（ユーザーがこのタスクに添付できるように）

## このあと人がすること（Claude Code はしない）
`sudo python3 -m m6fan probe --write-test` で、ファンを一度だけ20秒固定して戻す試験。結果の `recommended_write_method` で常駐の設定を決める。
