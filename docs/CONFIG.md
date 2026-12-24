# m6fan の設定

既定値は `m6fan/config.py` の `DEFAULTS`。設定ファイルに書いた項目だけが上書きされる。知らない項目名はエラーで止まる。

- 場所: `$XDG_CONFIG_HOME/m6fan/config.json`。`XDG_CONFIG_HOME` がなければ `~/.config/m6fan/config.json`。ファイルがなければすべて既定値で動く。
- デーモンは root で動き、ユーザーの環境変数を見られないので、launchd から `--config` で場所を渡す。nix では `services.m6fan.configFile`（既定は `/Users/<primaryUser>/.config/m6fan/config.json`）。
- 反映: `m6fan check-config` で確かめてから `sudo launchctl kill SIGHUP system/local.m6fan`。読み直しに失敗したときは前の設定のまま動き、`config_error` を記録する。`start_mode` `monitor_only` `log_keep_days` の変更には再起動が要る。
- `log_dir` `socket_path` `socket_group` は設定ファイルに書けない。一般ユーザーが書けるファイルから、root がファイルを作ったり消したりする場所を変えられないようにするため。場所は起動時の `--log-dir` と `--socket` で変える。

| 項目 | 既定 | 説明 |
|---|---|---|
| `gpu_sensors` | `["hid:*GPU*", "smc:Tg*"]` | 制御に使う GPU 温度。ファンは GPU と CPU の高いほうの温度で動く。ワイルドカード可、合うものの最高値を使う。`probe --watch` の結果で絞る。M6 (Mac18,5, macOS 27.4) では名前に GPU を含む HID センサーはなく、`smc:Tg*` の18個が GPU 負荷で上がった（2026-12-24 の確認） |
| `cpu_sensors` | `["hid:pACC*", "smc:Tp*", "smc:Te*"]` | 制御に使う CPU 温度。合うものの最高値を使う。GPU と CPU のどちらかが読めない間は macOS に任せる。`[]` にするとその側を制御に使わない（制御中は macOS もファンを上げられないので、CPU を外すのは勧めない） |
| `curve` | `[[60,"min"],[70,2200],[78,3200],[85,"max"]]` | [°C, rpm] の折れ線。GPU と CPU の高いほうの温度を当てる。最初の点より低いと macOS に任せる。最後は 92°C 以下で `"max"` が必須 |
| `hysteresis_c` | 3.0 | 下げるときはこの分だけ冷えてから |
| `release_after_s` | 90 | 曲線より下でこの秒数が続いたら macOS に返す |
| `ramp_down_rpm_per_s` | 60 | 下げる速さの上限（上げるのは即時） |
| `min_change_rpm` | 100 | これより小さい変更は書かない（書き込み回数を減らす） |
| `emergency_c` | 95.0 | これ以上はモードに関係なく最大回転。70〜100 の範囲のみ |
| `start_mode` | `curve` | 起動時のモード（`curve` `auto` `max`） |
| `monitor_only` | false | true なら SMC に一切書かない（`--monitor-only` と同じ） |
| `write_method` | `md` | `md`（モードキー=1 と目標回転数）か `ftst`（先に Ftst=1）。`probe --write-test` の結果に合わせる |
| `control_interval_s` | 2.0 | 温度を読む間隔（0.5 以上） |
| `log_interval_s` | 10.0 | ログ1行の間隔 |
| `log_dir` | `/var/log/m6fan` | 設定ファイルには書けない |
| `log_keep_days` | 14 | |
| `socket_path` / `socket_group` | `/var/run/m6fan.sock` / `admin` | TUI からモードを変えられるのはこのグループの人。設定ファイルには書けない |
| `manual_timeout_min` | 30 | manual と max はこの分数で curve に戻る |
| `fan_follow_tolerance_rpm` / `fan_follow_grace_s` | 300 / 20 | 回転数が指示に届かないと判断する幅と猶予 |
| `log_gpu_util` | true | ログ1行ごとに ioreg で GPU 使用率を読む |

## AI が設定を変えるときの決まり

- 曲線は単調に上がること、最後の点は 92°C 以下で `"max"`。`emergency_c` は上げない方向の変更だけ提案する。
- 1回に変えるのは1〜2項目。変更前後で比べられるよう、変更した日時を伝える（デーモンは `config_reloaded` を記録する）。
- `monitor_only` を false にするのは、人が `probe --write-test` の成功を確かめてから。
