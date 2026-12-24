# AI エージェント向けの手引き（Claude Code、Codex など）

## このリポジトリでの仕事

- ログを読んで設定を改善する: `docs/LOGS.md` の手順で読み、`docs/CONFIG.md` の決まりの中で設定 JSON の差分を提案する。
- コードを直す: `python3 -m unittest discover tests` が通ること。`m6fan/control.py` は入出力を持たないまま保つ。
- `m6fan/macio.py` か `m6fan/probe.py` を変えたら `python3 tools/make_standalone_probe.py` で `dist/m6fan_probe.py` を作り直す。

## してはいけないこと（人の確認が要る）

- `sudo` を使うこと、SMC への書き込み（`probe --write-test`、`--restore`、デーモンを書き込みありで動かす）
- launchd への登録や nix の設定の適用（`darwin-rebuild switch` など）
- `~/.config/m6fan/config.json` を直接書き換えること（差分を提案して人が反映する）

## 確かめるときのコマンド（読むだけ、root 不要）

```sh
python3 -m m6fan probe                 # センサーとキーの一覧
python3 -m m6fan status                # デーモンの今の状態
python3 -m m6fan report --hours 24 --json
```
