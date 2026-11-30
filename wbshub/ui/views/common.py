import os
from tkinter import filedialog, messagebox

from ... import clock
from ...services import entities


STATUS_LABELS = entities.STATUS_LABELS
ISSUE_STATUS_LABELS = entities.ISSUE_STATUS_LABELS
RISK_STATUS_LABELS = entities.RISK_STATUS_LABELS
SEVERITY_LABELS = entities.SEVERITY_LABELS
WAITING_LABELS = entities.WAITING_LABELS
CONTRACT_LABELS = entities.CONTRACT_LABELS
DIRECTION_LABELS = entities.DIRECTION_LABELS
EVENT_LABELS = entities.EVENT_LABELS
NOTIFY_LABELS = entities.NOTIFY_LABELS
CHANNEL_LABELS = entities.CHANNEL_LABELS
FORMAT_LABELS = entities.FORMAT_LABELS
EMPLOYMENT_LABELS = entities.EMPLOYMENT_LABELS
PRIORITY_LABELS = entities.PRIORITY_LABELS
CHANNEL_OPTIONS = entities.CHANNEL_OPTIONS
ENTITY_LABELS = entities.ENTITY_LABELS


def reverse_map(mapping):
    return {label: value for value, label in mapping.items()}


WORK_STATUS = reverse_map(STATUS_LABELS)




def date_text(value):
    return clock.human_date(value)


def member_options(conn, project_id, include_blank=False, blank_label="なし"):
    rows = conn.execute(
        "SELECT m.id, m.name, c.name AS company FROM members m LEFT JOIN companies c ON c.id = m.company_id "
        "WHERE m.project_id = ? AND m.active = 1 ORDER BY m.id",
        (project_id,),
    ).fetchall()
    labels = []
    mapping = {}
    if include_blank:
        labels.append(blank_label)
        mapping[blank_label] = None
    for row in rows:
        label = f"{row['name']}（{row['company'] or '-'}）"
        labels.append(label)
        mapping[label] = row["id"]
    return labels, mapping





def selected_id(tree):
    selection = tree.selection()
    if not selection:
        return None
    try:
        return int(selection[0])
    except ValueError:
        return None


def parse_date_input(value, field="日付"):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return clock.parse_date(value)
    except ValueError:
        raise ValueError(f"{field}は YYYY-MM-DD 形式で入力してください。")




def set_combo_value(combo, mapping, value):
    for label, item in mapping.items():
        if item == value:
            combo.set(label)
            return
    for code, label in mapping.items():
        if code == value:
            combo.set(label)
            return
    if mapping:
        first_key, first_value = next(iter(mapping.items()))
        combo.set(first_key if not isinstance(first_value, str) else first_value)




def save_bytes(parent, filename, data, *, show_confirmation=True):
    path = filedialog.asksaveasfilename(
        parent=parent,
        initialfile=filename,
        defaultextension=os.path.splitext(filename)[1],
        filetypes=[("Excel", "*.xlsx")] if filename.endswith(".xlsx") else [("CSV", "*.csv"), ("すべて", "*.*")],
    )
    if not path:
        return None
    with open(path, "wb") as handle:
        handle.write(data)
    if show_confirmation:
        messagebox.showinfo("保存しました", path, parent=parent)
    return path






