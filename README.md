# Hide Cursor While Typing

日本語 | [English](README.en.md)

タイピング中はマウスカーソルを隠す — Windowsと同じ挙動を **GNOME / Wayland** で実現します。
キーを打ち始めるとカーソルが消え、マウスを動かしたりクリックしたりするとすぐに戻ります。

![デモ: 導入前後でタイピング中のカーソル表示を比較](docs/demo.gif)

## なぜ2部構成なのか

Waylandではアプリケーションがコンポジタのカーソルを制御できません。そのため、X11時代の定番ツール（`xbanish`、`unclutter -keystroke`）はWaylandで使えず、[elcste/hide-cursor](https://github.com/elcste/hide-cursor) も「非アクティブ時」にしかカーソルを隠せず、「タイピング中」の非表示はできません。

そこで本プロジェクトは、連携する2つの部品で構成されています。

1. **GNOME Shell拡張**（`extension.js`）— コンポジタ内部で動作し、小さなD-Bus APIを公開して、`Meta.CursorTracker.set_pointer_visible()` で実際にポインタを表示／非表示します。
2. **デーモン**（`daemon/hide_cursor_while_typing.py`）— `/dev/input` デバイスを `evdev` で監視し、タイピングとマウス移動を判定して、セッションD-Bus経由で拡張を呼び出す小さなPythonプログラムです。

```
/dev/input/event*  --evdev-->  daemon  --D-Bus-->  GNOME Shell extension
                                                        |
                                                        v
                                        Meta.CursorTracker.set_pointer_visible()
```

## 動作要件

- GNOME Shell 45、46、47（Waylandセッション）
- Python 3 と `evdev`、`dbus`（およびPyGObject）— Debian/Ubuntuの場合：
  `sudo apt install python3-evdev python3-dbus python3-gi`
- 自分のシートの入力デバイスを読む権限。通常は [systemd-logind](https://www.freedesktop.org/wiki/Software/systemd/logind/) がアクティブなローカルセッションへ自動的に付与します。権限エラーが出る場合は、ユーザーを `input` グループに追加して再ログインしてください：
  `sudo usermod -aG input $USER`

X11環境ではこのプロジェクトは不要です。[xbanish](https://github.com/jcs/xbanish) を使ってください。

## インストール

```sh
git clone https://github.com/kuraneko1/hide-cursor-while-typing.git
cd hide-cursor-while-typing
./install.sh
```

その後、**ログアウトして再ログイン**し（Wayland上のGNOMEはログイン時にしか新しい拡張を検出しません。`gnome-shell --replace` は使わないでください）、次を実行します。

```sh
gnome-extensions enable hide-cursor-while-typing@kuraneko1
```

デーモンはsystemdの*ユーザー*サービスで管理されます。

```sh
systemctl --user status hide-cursor-while-typing.service   # 状態確認
systemctl --user enable --now hide-cursor-while-typing.service
journalctl --user -u hide-cursor-while-typing.service -f   # ログ
```

### デーモンのオプション

```
--auto-show-ms N          最後のキー入力からNミリ秒後にカーソルを再表示する
                          （0 = マウスが動くまで隠れたまま。デフォルト、Windows式）
--motion-threshold N      カーソルを表示するのに必要なREL_X/Y移動量
                          （デフォルト3。大きくするとノイズの多いセンサーを
                          より強くフィルタする。1 = どんな移動でも表示）
--motion-decay-ms N       移動が無い時間がこのミリ秒数経過するごとに、
                          蓄積した移動量が1単位減衰する（デフォルト100）。
                          孤立したセンサーノイズが時間とともに
                          積み上がることはない
--no-ignore-modifiers     修飾キー単独の押下（Ctrl、Altなど）でもカーソルを隠す
--dry-run                 D-Busを呼ばず、Hide/Showリクエストを表示する
--selftest                内蔵の合成イベントテストを実行する
```

オプションを追加するには `~/.config/systemd/user/hide-cursor-while-typing.service` の `ExecStart` を編集し、`systemctl --user daemon-reload` と `systemctl --user restart hide-cursor-while-typing.service` を実行してください。

## アンインストール

```sh
./uninstall.sh
```

## 注意点とトラブルシューティング

- **カーソルテーマは含まれていません。** このリポジトリにはカーソルテーマの配布パッケージ（作者が使っているWindows由来のFES系テーマなど）は同梱されていません。スクリーンショットのようなアニメーションカーソルテーマが欲しい場合は、各自で配布元からダウンロードし、別途変換・インストールしてください（ANI/CURパッケージの変換には [`xcursorgen`](https://gitlab.freedesktop.org/xorg/app/xcursorgen) と [`icotool`](https://www.nongnu.org/icoutils/) が使えます）。
- 起動済みのアプリケーションはWayland上で自前のクライアント側カーソルを持ち続けます。この拡張が制御するのは、タイピング中にテキストと重なるコンポジタ側のカーソルです。
- カーソルが全く隠れない場合：拡張は有効になっていますか（`gnome-extensions list --enabled`）？ `systemctl --user status hide-cursor-while-typing` にデバイス権限のエラーは出ていませんか？
- タイピング中でマウスも動かしていないのにカーソルがちらついて戻る場合：（ワイヤレス）マウスがセンサーノイズを出している可能性が高いです。移動量の蓄積は時間とともに減衰するのでノイズが積み上がることはありません。`--motion-threshold N`（デフォルト3）はカーソルを表示するのに必要な意図的な移動量を設定します。センサーのノイズが特に多い場合は値を上げてください。
- カーソルが隠れたまま戻らない場合：マウスを動かしてください。または安全策として `--auto-show-ms 3000` を使ってください。

## ライセンス

[MIT](LICENSE)
