# WBSHub

プロジェクト管理の視点で、シンプルで直感的な操作を目指したWindows向けWBSアプリです。WBSとガントチャートを同じ行で表示します。現在は開発中のプレビュー版です。

![WBSHubの画面。架空のプロジェクトのWBSとガントチャートを表示](docs/preview.png)

進捗率は数値入力に加え、ガントチャートのバーをドラッグして更新できます。ドラッグ中は進捗率と進捗線がその場で変わります。

https://github.com/user-attachments/assets/0db885c0-3405-4f68-b7b0-8d029597b59a

- タスクを階層に分け、計画日・実績日・担当・前提タスクを記録できます。
- 遅延や前提の問題を確認し、リスクと対応方針をタスクに紐づけられます。
- `.xlsx` の作業表を取り込み、Excel・CSV・印刷用HTMLへ出力できます（仕様は検討中）。

## はじめる

[プレリリースの配布ページ](https://github.com/teiruto/WBSHub/releases/tag/v0.1.0)から `WBSHub.exe` をダウンロードして起動します。

サンプルの起動方法、データの保存場所、ソースからの起動・ビルド手順は[使い方](docs/使い方.md)をご覧ください。

## フィードバック

- [バグを報告する](https://github.com/teiruto/WBSHub/issues/new?template=bug_report.yml)
- [機能を要望する](https://github.com/teiruto/WBSHub/issues/new?template=feature_request.yml)

## ライセンス

[MIT License](LICENSE)
