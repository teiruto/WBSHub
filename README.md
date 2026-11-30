# WBSHub

> **開発中のプレビュー版です。** 操作や仕様は今後変更されることがあります。

プロジェクト管理目線で、シンプルかつ直感的に使いやすいWBS。を目指したWindowsアプリです。

![WBSHubの画面。架空の在庫管理システム刷新サンプルのWBSとガントチャートを表示](docs/preview.png)

数値の入力以外に、ガントチャートのバーをドラッグで進捗率と進捗線が動的に更新できます。

https://github.com/user-attachments/assets/0db885c0-3405-4f68-b7b0-8d029597b59a

- タスクを階層に分け、計画日・実績日・担当・前提タスクを記録できます。
- 遅延や前提の問題を確認し、リスクと対応方針をタスクに紐づけられます。
- `.xlsx` の作業表を取り込み、Excel・CSV・印刷用HTMLへ出力できます。　※検討中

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
