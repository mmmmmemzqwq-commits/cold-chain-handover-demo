"""Local SQLite vehicle register. Every operation owns its connection."""

import re
import sqlite3
import unicodedata
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path


TYPES = ("van", "truck", "trailer", "other")
STATUSES = ("available", "in_transit", "maintenance", "inactive")
FIELDS = ("plate", "vehicle_type", "capacity_kg", "status", "note")
PLATE = re.compile(r"[A-Z0-9\u3400-\u9fff-]{4,16}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY,
    plate TEXT UNIQUE NOT NULL,
    vehicle_type TEXT NOT NULL,
    capacity_kg INTEGER,
    status TEXT NOT NULL,
    note TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""


class VehicleError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def validate_vehicle(body):
    if not isinstance(body, dict) or set(body) != set(FIELDS):
        raise VehicleError("fields", "车辆字段不完整或包含未知字段。")
    plate, vehicle_type, capacity, status, note = (body[field] for field in FIELDS)
    if not isinstance(plate, str) or len(plate) > 64:
        raise VehicleError("plate", "请输入有效的车牌或内部编号。")
    plate = re.sub(r"[\s·・]", "", unicodedata.normalize("NFKC", plate)).upper()
    if not PLATE.fullmatch(plate):
        raise VehicleError("plate", "车牌或内部编号归一化后须为 4–16 个汉字、英文字母、数字或短横线。")
    if vehicle_type not in TYPES:
        raise VehicleError("vehicle_type", "请选择有效车型。")
    if status not in STATUSES:
        raise VehicleError("status", "请选择有效车辆状态。")
    if capacity is not None and (type(capacity) is not int or not 1 <= capacity <= 200000):
        raise VehicleError("capacity_kg", "核载须留空或为 1–200000 千克之间的整数。")
    if not isinstance(note, str) or len(note) > 200 or "\x00" in note:
        raise VehicleError("note", "备注最多 200 个字符，且不能含空字符。")
    try:
        note.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise VehicleError("note", "备注必须是有效的 Unicode 文本。") from exc
    return plate, vehicle_type, capacity, status, note.strip()


class VehicleStore:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=4)) as db:
            db.row_factory = sqlite3.Row
            with db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute(SCHEMA)
                yield db

    def list_all(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM vehicles ORDER BY id DESC")]

    def save(self, body, vehicle_id=None):
        values = validate_vehicle(body)
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        try:
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if vehicle_id is None:
                    cursor = db.execute(
                        "INSERT INTO vehicles(plate, vehicle_type, capacity_kg, status, note, registered_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)", (*values, now, now),
                    )
                    vehicle_id = cursor.lastrowid
                else:
                    if values[3] != "in_transit" and db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trips'"
                    ).fetchone() and db.execute(
                        "SELECT 1 FROM trips WHERE vehicle_id=? AND status='active'", (vehicle_id,)
                    ).fetchone():
                        raise VehicleError("vehicle_busy", "车辆有未归档行程，请先到运营工作台结束行程。", 409)
                    cursor = db.execute(
                        "UPDATE vehicles SET plate=?, vehicle_type=?, capacity_kg=?, status=?, note=?, "
                        "updated_at=? WHERE id=?", (*values, now, vehicle_id),
                    )
                    if not cursor.rowcount:
                        raise VehicleError("not_found", "找不到该车辆，请重新载入台账。", 404)
                row = db.execute("SELECT * FROM vehicles WHERE id=?", (vehicle_id,)).fetchone()
                return dict(row)
        except sqlite3.IntegrityError as exc:
            if (getattr(exc, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE"
                    or str(exc) == "UNIQUE constraint failed: vehicles.plate"):
                raise VehicleError("duplicate_plate", "此车牌或内部编号已登记，请编辑已有记录。", 409) from exc
            raise
