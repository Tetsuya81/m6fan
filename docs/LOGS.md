# m6fan のログの形（AI 向けの説明も兼ねる）

置き場所: `/var/log/m6fan/m6fan-YYYY-MM-DD.jsonl`（1日1ファイル、既定で14日分を残す。誰でも読める 0644）。
1行が1つの JSON。`kind` で2種類に分かれる。時刻は `ts`（ローカル時刻 ISO 8601）と `t`（UNIX 秒）。`v` は形の版で、いまは 1。

負荷: 温度とファンを `control_interval_s`（2秒）ごとに読み、ログは `log_interval_s`（10秒）ごとに1行だけ書く。1日およそ 8,640 行、3MB 前後。

## kind = "sample"（10秒ごとの要約）

| 項目 | 意味 |
|---|---|
| `mode` | `curve`（温度で自動）、`auto`（macOS に任せる）、`manual`、`max` |
| `engaged` | true なら m6fan がファンを握っている。false なら macOS が制御 |
| `reason` | その時点の判断理由: `below_curve` `engage` `rising` `falling` `hold` `cooling` `release` `emergency` `no_sensor` `mode_*` |
| `gpu_c` / `gpu_c_max` / `gpu_c_avg` | GPU 温度（最後の値・区間の最大・平均、°C） |
| `gpu_sensor` | いちばん熱かった GPU センサーの名前（`hid:...` か `smc:...`） |
| `cpu_c` / `cpu_c_max` / `cpu_sensor` | CPU 温度（最後の値・区間の最大）と、いちばん熱かったセンサー |
| `control_c` / `control_c_max` / `control_source` | ファンを決めた温度（GPU と CPU の高いほう。最後の値・区間の最大）と、それが `gpu` か `cpu` か。片方でも読めなければ null |
| `fans` | `[{id, rpm, target, min, max, manual}]` |
| `cmd_rpm` | m6fan が指示した回転数（macOS 任せなら null） |
| `thermal` | macOS の熱の状態 `nominal` `fair` `serious` `critical`。`serious` 以上は性能を落としている合図 |
| `gpu_util` | GPU 使用率 %（ioreg、読めなければ null） |
| `writes` | false ならファンへの書き込みを止めて監視だけしている |
| `n` / `loop_ms` | 区間の読み取り回数と、1回の処理にかかった最長時間 |

## kind = "event"（変化と異常、起きたときだけ）

`type` の一覧:

- 通常: `start`（設定を含む）`stop` `released` `engage` `release` `mode_change` `mode_expired` `config_reloaded`
- 異常（`m6fan report` が拾う）:
  - `fan_not_following`: 指示した回転数に `fan_follow_grace_s` 秒たっても届かない
  - `manual_lost`: macOS がファンを取り返した（60秒に1回まで記録）
  - `write_error` / `writes_disabled`: SMC への書き込み失敗。3回続くと監視だけに切り替える
  - `sensor_missing` / `sensor_error` / `sensor_back`: GPU か CPU のセンサーが見つからない・読めない・戻った（`source` でどちらか分かる。ない間は macOS に任せる）
  - `over_temp`: `emergency_c` に達した（最大回転にする）
  - `thermal_state`: macOS の熱の状態が変わった
  - `tick_error` / `config_error`

## AI がログを読むとき

1. まず `m6fan report --hours 24 --json` の要約を見る（中身は `m6fan/report.py`）。
2. 気になる時間帯だけ jsonl を `jq` などで絞る。例:
   `jq -c 'select(.kind=="event")' /var/log/m6fan/m6fan-2027-01-05.jsonl`
3. 判断の軸:
   - `thermal` が `serious` 以上なのにファンが最大でない → 曲線を早める（低い温度で上げ始める）。
   - GPU か CPU が高いのに `engaged` が false → `gpu_sensors` / `cpu_sensors` が合っていない可能性。
   - `fan_not_following` や `manual_lost` が多い → 書き込み方式（`write_method`）を見直す。
   - 涼しいのにファンが長く回っている → `release_after_s` を短く、または曲線の開始温度を上げる。
4. 変えてよい設定と範囲は `docs/CONFIG.md`。変更案は設定 JSON の差分で出し、理由をログの数字で示す。
