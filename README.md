# WBSHub

> **開発中のプレビュー版です。** 操作や仕様は今後変更されることがあります。

WBSとガントチャートを同じ行で見ながら、作業の計画と進捗を管理するWindowsアプリです。

![WBSHubの画面。架空の在庫管理システム刷新サンプルのWBSとガントチャートを表示](docs/preview.png)

ガントのバーをドラッグすると、進捗率と進捗線がその場で変わります。操作デモは約28秒で、音声はありません。

https://github.com/user-attachments/assets/2f91d3df-efce-4062-bfed-e4501ddc68ac

- タスクを階層に分け、計画日・実績日・担当・前提タスクを記録できます。
- 遅延や前提の問題を確認し、リスクと対応方針をタスクに紐づけられます。
- `.xlsx` の作業表を取り込み、Excel・CSV・印刷用HTMLへ出力できます。

## はじめる

[v0.1.0 プレリリース](https://github.com/teiruto/WBSHub/releases/tag/v0.1.0) の **Assets** から `WBSHub.exe` をダウンロードして起動します。実行ファイルにはコード署名がありません。ソースから起動する場合は、Windows版Python 3.13とTkinterを用意して `pythonw WBSHub.pyw` を実行します。

架空のサンプルを試すには、PowerShellで次を実行します。

```powershell
.\WBSHub.exe --demo --home "$env:TEMP\WBSHub-demo"
```

初期設定では、作業データを `%LOCALAPPDATA%\WBSHub\data` に保存します。別のPCに移す場合は、「ファイル」メニューで `.wbshub` ファイルに保存します。

詳しい操作とビルド手順は [使い方](docs/使い方.md) をご覧ください。

## ライセンス

[MIT License](LICENSE)
