# WBSHub

[![Windowsビルド](https://github.com/teiruto/WBSHub/actions/workflows/build-windows.yml/badge.svg?branch=main)](https://github.com/teiruto/WBSHub/actions/workflows/build-windows.yml) [![MIT License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

シンプルで直感的な操作が可能な、プロジェクト管理に耐えるWBSを目指しています。
現在は開発中のプレビュー版です。

![WBSHubの画面。架空のプロジェクトのWBSとガントチャートを表示](docs/preview.png)

## 概要

作業一覧と日程を確認するたびに画面を切り替える手間を減らすために作りました。WBSとガントチャートを同じ行に並べ、作業の階層と日程を見比べながら進捗を更新できます。

## 主な機能

- タスクを階層に分け、計画日・実績日・担当・前提タスクを記録できます。
- 進捗率は数値入力とガントチャートのバーのドラッグで更新できます。ドラッグ中は進捗率と進捗線がその場で変わります。
- 遅延や前提の問題を確認し、リスクと対応方針をタスクに紐づけられます。
- `.xlsx` の作業表を取り込み、Excel・CSV・印刷用HTMLへ出力できます（仕様は検討中）。

## 操作デモ

https://github.com/user-attachments/assets/0db885c0-3405-4f68-b7b0-8d029597b59a

[ブラウザーで操作デモを見る（MP4）](https://teiruto.pages.dev/works/wbshub/progress-demo.mp4)

## はじめ方

### exeから起動する

[プレリリースの配布ページ](https://github.com/teiruto/WBSHub/releases/tag/v0.1.0)から `WBSHub.exe` をダウンロードして起動します。

### ソースから起動する

WindowsにGitとPython 3.13（Tkinter付き）を用意し、PowerShellで実行します。

```powershell
git clone https://github.com/teiruto/WBSHub.git
Set-Location WBSHub
pythonw .\WBSHub.pyw
```

サンプルの起動方法、データの保存場所、詳しい操作は[使い方](docs/使い方.md)をご覧ください。

## 技術スタック

| 用途 | 技術 |
| --- | --- |
| アプリ・画面 | Python 3.13、Tkinter |
| ローカルデータ保存 | SQLite |
| Windows実行ファイルの作成 | PyInstaller |
| Windowsビルドの自動化 | GitHub Actions（手動起動） |

## アーキテクチャ

```text
WBSHub.pyw         アプリの起動
wbshub/ui/         Tkinterの画面と操作
wbshub/services/   タスク・進捗・入出力の処理
wbshub/db.py       ローカルSQLiteへの接続と初期化
```

## テスト

Windowsのデスクトップセッションで、クローンしたフォルダーからサンプルのテストを実行できます。

```powershell
python -m unittest discover -s tests -p test_wbs_hub.py -k test_wbs_demo
```

## フィードバック

- [バグを報告する](https://github.com/teiruto/WBSHub/issues/new?template=bug_report.yml)
- [機能を要望する](https://github.com/teiruto/WBSHub/issues/new?template=feature_request.yml)

## ライセンス

[MIT License](LICENSE)
