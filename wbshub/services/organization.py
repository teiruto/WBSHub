"""Project organization and explicitly saved notification recipients."""
import json
import re

from .. import clock
from ..db import log_audit
from . import records



def valid_email(value):
    return bool(re.fullmatch(r"[^\s@<>;,]+@[^\s@<>;,]+\.[^\s@<>;,]+", value or ""))












def save_member(conn, project_id, data, actor_id=None):
    name, email = str(data.get("name") or "").strip(), str(data.get("email") or "").strip()
    role = str(data.get("role") or "").strip()
    if not name or not role or not valid_email(email):
        raise ValueError("名前・役割・有効なメールアドレスを入力してください")
    company_id = data.get("company_id")
    if not conn.execute("SELECT 1 FROM companies WHERE id=? AND project_id=?", (company_id, project_id)).fetchone():
        raise ValueError("このプロジェクトの会社を選択してください")
    member_id = data.get("id")
    if conn.execute("SELECT 1 FROM members WHERE project_id=? AND lower(email)=lower(?) AND id!=COALESCE(?,-1)",
                    (project_id, email, member_id)).fetchone():
        raise ValueError("同じメールアドレスのメンバーが既に登録されています")
    manager_id = data.get("manager_member_id")
    if manager_id is not None and not conn.execute("SELECT 1 FROM members WHERE id=? AND project_id=? AND active=1",
                                                   (manager_id, project_id)).fetchone():
        raise ValueError("このプロジェクトの有効な報告先を選択してください")
    if member_id:
        existing = conn.execute("SELECT * FROM members WHERE id=? AND project_id=?", (member_id, project_id)).fetchone()
        if not existing:
            raise ValueError("メンバーが見つかりません")
        if dict(existing).get("contract_id") and existing["company_id"] != company_id:
            raise ValueError("契約が設定されたメンバーの会社変更はできません")
        conn.execute("UPDATE members SET name=?,email=?,role=?,company_id=?,active=? WHERE id=?",
                     (name, email, role, company_id, int(bool(data.get("active", True))), member_id))
    else:
        member_id = conn.execute(
            "INSERT INTO members(project_id,company_id,name,email,role,employment_type,work_style,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (project_id, company_id, name, email, role, "", "", clock.iso())).lastrowid
        conn.execute("UPDATE members SET active=? WHERE id=?", (int(bool(data.get("active", True))), member_id))
    records.update_manager(conn, member_id, manager_id, actor_id)
    log_audit(conn, project_id, "PM", "save_organization_member", "member", member_id,
              json.dumps({"name": name, "email": email, "role": role}, ensure_ascii=False))
    return member_id
