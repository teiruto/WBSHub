import csv
import io
from collections import Counter
from uuid import uuid4

from . import organization


AFFILIATIONS = {"社内": "internal", "お客様": "customer"}
ROLES = ("PM", "サブPM", "リーダー", "サブリーダー", "担当")
FIELDS = ("affiliation", "role", "company", "name", "email", "phone")
HEADERS = ("区分", "役割・グループ名称", "会社名", "氏名", "メールアドレス", "電話番号")


def _validate(data):
    row = {key: str(data.get(key) or "").strip() for key in FIELDS}
    if row["affiliation"] not in AFFILIATIONS:
        raise ValueError("区分は「社内」または「お客様」を指定してください。")
    if not row["role"]:
        raise ValueError("役割・グループ名称を入力してください。")
    return row


def parse_text(text):
    text = text.lstrip("\ufeff")
    delimiter = "\t" if "\t" in text else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    result = []
    first = True
    try:
        for values in reader:
            cells = [cell.strip() for cell in values]
            if not any(cells):
                continue
            if first and tuple(cells[:2]) == HEADERS[:2]:
                first = False
                continue
            first = False
            if not 2 <= len(cells) <= len(FIELDS):
                raise ValueError("区分と役割・グループ名称を先頭に、6列以内で貼り付けてください。")
            result.append(_validate(dict(zip(FIELDS, cells))))
    except (csv.Error, ValueError) as exc:
        raise ValueError(f"{reader.line_num}行目：{exc}") from exc
    if not result:
        raise ValueError("登録する行がありません。")
    return result


def get_assignees(conn, project_id):
    rows = conn.execute(
        "SELECT m.id, m.role, COALESCE(d.company_name,c.name) AS company, "
        "COALESCE(d.personal_name,m.name) AS name, COALESCE(d.email, "
        "CASE WHEN m.email LIKE '%@wbs.invalid' THEN '' ELSE m.email END) AS email, "
        "COALESCE(d.phone,'') AS phone, COALESCE(d.affiliation,c.kind) AS affiliation, "
        "m.daily_capacity_hours AS capacity "
        "FROM members m JOIN companies c ON c.id=m.company_id "
        "LEFT JOIN wbs_assignee_details d ON d.member_id=m.id "
        "WHERE m.project_id=? AND m.active=1 ORDER BY m.id", (project_id,),
    )
    return [dict(row, affiliation="お客様" if row["affiliation"] == "customer" else "社内") for row in rows]


def member_options(conn, project_id):
    rows = get_assignees(conn, project_id)
    def label(row):
        name = row["name"] or row["role"]
        return f"{name}（{row['company']}）" if row["company"] else name

    counts = Counter(map(label, rows))
    mapping = {"未割当": None}
    for row in rows:
        display = label(row)
        if counts[display] > 1 or display in mapping:
            display = f"{display}［{row['affiliation']}・{row['role']}］#{row['id']}"
        mapping[display] = row["id"]
    return list(mapping), mapping


def save_assignee(conn, project_id, data, *, member_id=None, actor_id=None):
    row = _validate(data)
    existing = conn.execute("SELECT * FROM members WHERE project_id=? AND id=? AND active=1",
                            (project_id, member_id)).fetchone()
    if member_id is not None and existing is None:
        raise ValueError("担当者が見つかりません。")
    company_name = row["company"] or row["affiliation"]
    company = conn.execute("SELECT id FROM companies WHERE project_id=? AND name=?", (project_id, company_name)).fetchone()
    affiliation = AFFILIATIONS[row["affiliation"]]
    company_id = company["id"] if company else conn.execute(
        "INSERT INTO companies(project_id,name,kind) VALUES(?,?,?)", (project_id, company_name, affiliation),
    ).lastrowid

    email = row["email"]
    if not organization.valid_email(email) or conn.execute(
        "SELECT 1 FROM members WHERE project_id=? AND lower(email)=lower(?) AND id!=COALESCE(?,-1)",
        (project_id, email, member_id),
    ).fetchone():
        email = existing["email"] if existing and existing["email"].endswith("@wbs.invalid") else f"{uuid4().hex}@wbs.invalid"
    member = dict(existing) if existing else {}
    member.update(name=row["name"] or row["role"], role=row["role"], company_id=company_id, email=email)
    key = organization.save_member(conn, project_id, member, actor_id)
    conn.execute(
        "INSERT INTO wbs_assignee_details(member_id,affiliation,company_name,personal_name,email,phone) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(member_id) DO UPDATE SET affiliation=excluded.affiliation,company_name=excluded.company_name,"
        "personal_name=excluded.personal_name,email=excluded.email,phone=excluded.phone",
        (key, affiliation, row["company"], row["name"], row["email"], row["phone"]),
    )
    return key
