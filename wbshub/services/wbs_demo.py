import json
from datetime import date, timedelta

from . import wbs_brief


PROJECT_NAME = "サンプル｜在庫管理システム刷新"
PROJECT_SCOPE = (
    "架空の物流拠点で使う在庫管理システムを1年間で刷新します。"
    "入荷・出荷・棚卸を対象とし、現行調査から設計・実装・試験・切替を経て運用部門へ引き継ぎます。"
)
REFERENCE_DATE = date(2026, 9, 1)

# Each phase has nine work packages and ten steps per package: 1,000 WBS rows.
PHASES = (
    (
        "企画・立ち上げ", "2026-07-01", "2026-07-31", "企画承認",
        "現行業務棚卸し、物流拠点調査、現行システム調査、改善目標、刷新範囲、費用試算、体制、リスク、推進計画",
        "資料を集める、関係者にヒアリングする、現状を整理する、課題を記録する、影響を見積もる、対応案を作る、優先順位を付ける、関係者と合意する、計画へ反映する、確認結果をまとめる",
    ),
    (
        "要件定義", "2026-07-27", "2026-09-04", "要件確定",
        "入荷、出荷、在庫引当、棚卸、ロット・期限、補充、外部連携、帳票、権限・監査",
        "業務フローを描く、通常処理を定義する、例外を洗い出す、入力・出力を定義する、運用ルールを決める、権限を確認する、受入条件を書く、現場レビューを行う、指摘を反映する、要件を確定する",
    ),
    (
        "基本設計", "2026-08-24", "2026-09-30", "基本設計承認",
        "入出荷画面、在庫照会画面、棚卸画面、バーコード読取、データモデル、外部API、バッチ処理、権限設計、運用監視",
        "設計対象を確認する、構成案を作る、操作や処理の流れを定義する、データ項目を整理する、例外時の動きを決める、試作で確かめる、関連設計と照合する、設計レビューを行う、指摘を反映する、設計書を確定する",
    ),
    (
        "詳細設計・開発準備", "2026-09-21", "2026-10-30", "実装着手承認",
        "入出荷機能、在庫照会、棚卸機能、マスタ管理、外部連携、帳票出力、共通認証、開発基盤、テスト基盤",
        "基本設計を読み合わせる、処理を分割する、インターフェースを決める、入力チェックを定義する、異常時の処理を定義する、ログ出力を設計する、単体試験条件を書く、開発環境で試す、レビュー結果を反映する、実装へ引き渡す",
    ),
    (
        "実装・単体試験", "2026-10-19", "2026-12-23", "単体試験完了",
        "入荷処理、出荷処理、在庫引当、棚卸処理、マスタ管理、外部連携、帳票出力、認証・認可、監視・ログ",
        "実装範囲を確定する、テストデータを用意する、基本処理を実装する、例外処理を実装する、ログを組み込む、コードレビューを行う、正常系を試験する、異常系を試験する、指摘を修正する、試験結果を登録する",
    ),
    (
        "結合試験", "2026-11-23", "2027-01-29", "結合試験完了",
        "入荷から棚入れ、出荷から引当解除、棚卸と在庫調整、ロット追跡、基幹連携、倉庫端末連携、帳票連携、認証連携、障害復旧",
        "接続先を確認する、試験環境を準備する、シナリオを書く、データを準備する、正常系を通す、境界値を確認する、異常系と復旧を試す、不具合を振り分ける、修正後に再試験する、合否を記録する",
    ),
    (
        "総合・非機能試験", "2027-01-18", "2027-03-05", "総合試験完了",
        "主要業務フロー、ピーク時性能、連携負荷、障害復旧、バックアップ、権限・監査、データ整合、運用監視、回帰試験",
        "合格基準を確認する、試験環境を構成する、観測項目を設定する、本番相当データを用意する、基準条件を試す、負荷・例外条件を試す、結果を分析する、改善内容を反映する、再試験する、判定をまとめる",
    ),
    (
        "移行準備・リハーサル", "2027-02-22", "2027-04-16", "移行計画承認",
        "商品マスタ、ロケーション、在庫残高、ロット履歴、ユーザー・権限、移行ツール、移行手順、切り戻し、移行判定",
        "移行元を確認する、件数と品質を調べる、変換ルールを決める、抽出手順を用意する、取込手順を用意する、リハーサルを行う、件数と値を照合する、所要時間を測る、課題を解消する、本番手順を確定する",
    ),
    (
        "受入・現場展開", "2027-04-05", "2027-05-21", "本番稼働承認",
        "入荷担当、出荷担当、棚卸担当、倉庫責任者、本部担当、管理者、サポート窓口、操作資料、稼働判定",
        "参加者を確認する、説明資料を準備する、練習用データを用意する、操作を説明する、業務を通しで試す、例外対応を試す、質問と指摘を整理する、手順を修正する、受入結果を確認する、展開準備を完了する",
    ),
    (
        "本番切替・安定化", "2027-05-10", "2027-06-30", "運用引き継ぎ完了",
        "本番環境、移行データ、現場端末、外部接続、初日確認、監視、問い合わせ対応、運用手順、運用引き継ぎ",
        "切替前の条件を確認する、確認担当を決める、作業を実施する、結果を照合する、初期状態を点検する、運用状況を記録する、問い合わせを整理する、残課題を引き継ぐ、完了条件を確認する、安定化結果をまとめる",
    ),
)
ASSIGNEES = ("佐伯（業務）", "三浦（物流）", "高瀬（設計）", "遠山（開発）", "相沢（品質）", "新田（運用）")


def _workdays(start, finish):
    first, last = date.fromisoformat(start), date.fromisoformat(finish)
    days = (first + timedelta(days=offset) for offset in range((last - first).days + 1))
    return [day for day in days if day.weekday() < 5]


def _sample_tasks():
    lines = []
    updates = {}
    for phase, (name, start, finish, milestone, packages, steps) in enumerate(PHASES, 1):
        workdays = _workdays(start, finish)
        lines.append(f"{phase} | {name}")
        for package, topic in enumerate(packages.split("、"), 1):
            code = f"{phase}.{package}"
            lines.append(f"{code} | {topic}")
            offset = ((package - 1) % 3) * 2
            end_buffer = 0 if package == 9 else max(1, 4 - offset)
            days = workdays[offset:len(workdays) - end_buffer]
            for step, action in enumerate(steps.split("、"), 1):
                task_code = f"{code}.{step}"
                first = days[(step - 1) * len(days) // 10]
                last = days[step * len(days) // 10 - 1]
                checkpoint = (package, step) == (9, 10)
                title = milestone if checkpoint else action
                predecessors = [f"{code}.{step - 1}"] if step > 1 else []
                if checkpoint:
                    first = last
                    predecessors.extend(f"{phase}.{other}.10" for other in range(1, package))
                owner = ASSIGNEES[(phase + package - 2) % len(ASSIGNEES)]
                lines.append(f"{task_code} | {title} | {owner} | {first} | {last} | {','.join(predecessors)}")
                ready = all(updates[predecessor]["actual_end"] for predecessor in predecessors)
                updates[task_code] = _sample_record(first, last, checkpoint, package, ready)
    return wbs_brief.parse_tasks("\n".join(lines)), updates


def _sample_record(start, end, checkpoint, package, ready):
    status, percent, started, finished = "not_started", 0, None, None
    notes = ""
    if not ready and start <= REFERENCE_DATE:
        notes = "前工程の完了を待っています。"
    elif end <= REFERENCE_DATE:
        if not checkpoint and package == 2 and 0 < (REFERENCE_DATE - end).days <= 3:
            status, percent, started = "in_progress", 65, start
            notes = "現場レビューの追加確認を待っています。"
        else:
            status, percent, started, finished = "done", 100, start, end
    elif start <= REFERENCE_DATE and not checkpoint:
        status, started = "in_progress", start
        percent = min(90, 20 + 15 * (package % 4) + 15 * (REFERENCE_DATE - start).days)
    kind = "milestone" if checkpoint else "task"
    return dict(kind=kind, status=status, progress_pct=percent, actual_start=started and started.isoformat(),
                actual_end=finished and finished.isoformat(), notes=notes)


def create_demo_project(conn):
    tasks, updates = _sample_tasks()
    project = wbs_brief.create_project(
        conn, PROJECT_NAME, PROJECT_SCOPE, tasks,
    )
    conn.executemany(
        "UPDATE work_items SET kind=:kind,status=:status,progress_pct=:progress_pct,actual_start=:actual_start,"
        "actual_end=:actual_end,notes=:notes WHERE code=:code AND project_id=:project_id",
        [dict(update, code=code, project_id=project["id"]) for code, update in updates.items()],
    )
    conn.execute("INSERT INTO wbs_view_settings(project_id,settings_json) VALUES(?,?)", (
        project["id"], json.dumps({"progress_date_rule": "manual", "progress_date": REFERENCE_DATE.isoformat()}),
    ))
    return project


def shorten_existing_demo_task_names(conn):
    rows = conn.execute("""
        SELECT task.id, task.name, parent.name AS topic, phase.name AS phase
        FROM projects project JOIN work_items task ON task.project_id=project.id
        JOIN work_items parent ON parent.id=task.parent_id
        JOIN work_items phase ON phase.id=parent.parent_id
        WHERE project.name=? AND project.scope=? AND instr(task.name, '　')>0
          AND task.archived=0 AND NOT EXISTS (
              SELECT 1 FROM work_items child WHERE child.parent_id=task.id AND child.archived=0
          )
        """, (PROJECT_NAME, PROJECT_SCOPE)).fetchall()
    if not rows:
        return
    generated_names = {
        (phase, topic, f"{topic}　{action}"): action
        for phase, _, _, _, packages, steps in PHASES
        for topic in packages.split("、")
        for action in steps.split("、")
    }
    conn.executemany("UPDATE work_items SET name=? WHERE id=? AND name=?", [
        (generated_names[key], row["id"], row["name"])
        for row in rows
        if (key := (row["phase"], row["topic"], row["name"])) in generated_names
    ])
