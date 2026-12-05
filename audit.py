"""Pure CSV-to-report transformation. No clock, filesystem, or network access."""

import csv
import hashlib
import io
import re
from datetime import datetime
from decimal import Decimal

FIELDS = ("record_id", "shipment_id", "recorded_at_local", "temp_c")
MAX_CSV_BYTES = 1024 * 1024
MAX_ROWS = 10000
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)")
LOCAL_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}")


class AuditError(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def decimal_value(value):
    if not isinstance(value, str) or len(value) > 32 or not NUMBER.fullmatch(value):
        return None
    return Decimal(value)


def read_groups(source):
    groups = {}
    count = 0
    duplicates = 0
    reader = csv.reader(io.StringIO(source.removeprefix("\ufeff"), newline=""), strict=True)
    try:
        if tuple(next(reader, ())) != FIELDS:
            raise AuditError("header", "CSV 表头须按顺序为：" + ",".join(FIELDS))
        while True:
            line = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not row:
                continue
            count += 1
            if count > MAX_ROWS:
                raise AuditError("size", f"每次最多审核 {MAX_ROWS} 条数据行。", 413)
            if len(row) != len(FIELDS) or any(len(value) > 256 for value in row):
                raise AuditError("row", f"第 {line} 行必须恰好 4 列，每列至多 256 字符。")
            if not row[0] or row[0] != row[0].strip() or not row[1].strip():
                raise AuditError("row", f"第 {line} 行须有记录 ID 和运单号；记录 ID 不能有首尾空白。")
            versions = groups.setdefault(row[0], {})
            key = tuple(row[1:])
            duplicates += key in versions
            versions.setdefault(key, []).append(line)
    except csv.Error as e:
        raise AuditError("csv", f"第 {reader.line_num or 1} 行附近的 CSV 格式不正确。") from e
    if not count:
        raise AuditError("empty", "CSV 只有表头，至少提供一条记录。")
    return groups, count, duplicates


def row_status(versions, lower, upper):
    if len(versions) > 1:
        return "conflict"
    (_, recorded, temperature), = versions
    if not temperature.strip():
        return "missing"
    value = decimal_value(temperature.strip())
    if value is None:
        return "invalid_temperature"
    try:
        if not LOCAL_TIME.fullmatch(recorded):
            return "invalid_time"
        datetime.fromisoformat(recorded)
    except ValueError:
        return "invalid_time"
    if lower is not None and value < lower:
        return "below"
    if value > upper:
        return "above"
    return "in_range"


def audit_csv(source, lower, upper):
    if not all(isinstance(s, str) for s in (source, lower, upper)):
        raise AuditError("request", "CSV、下限和上限必须以文本提供。")
    try:
        encoded = source.encode("utf-8")
    except UnicodeEncodeError as e:
        raise AuditError("encoding", "CSV 必须为有效的 UTF-8 文本。") from e
    if len(encoded) > MAX_CSV_BYTES:
        raise AuditError("size", "CSV 文件不能超过 1 MiB。", 413)
    lower, upper = lower.strip(), upper.strip()
    low, high = decimal_value(lower), decimal_value(upper)
    if high is None or (lower and low is None) or (low is not None and low > high):
        raise AuditError("range", "请填写有效的摄氏度上限；可选下限不得大于上限。")

    groups, count, duplicates = read_groups(source)
    records = []
    in_count = out_count = 0
    for record_id, versions in groups.items():
        status = row_status(versions, low, high)
        readings = [{"shipment_id": shipment, "recorded_at_local": recorded,
                     "temp_c": temp, "source_lines": lines}
                    for (shipment, recorded, temp), lines in versions.items()]
        records.append({"record_id": record_id, "status": status, "readings": readings,
                        "source_lines": sorted(line for item in readings for line in item["source_lines"])})
        in_count += status == "in_range"
        out_count += status in {"above", "below"}
    evaluated = in_count + out_count
    return {
        "report_version": 1,
        "input_sha256_utf8": hashlib.sha256(encoded).hexdigest(),
        "threshold": {"unit": "°C", "lower": lower or None, "upper": upper, "inclusive": True},
        "time_basis": "source_local_timezone_unknown",
        "summary": {"raw_rows": count, "duplicates": duplicates, "record_ids": len(records),
                    "evaluated": evaluated, "in_range": in_count, "out_of_range": out_count,
                    "needs_review": len(records) - evaluated},
        "rate": {"numerator": out_count, "denominator": evaluated},
        "records": records,
    }
