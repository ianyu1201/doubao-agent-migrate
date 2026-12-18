"""Deterministic offline baseline and comparison of user-provided results."""
from __future__ import annotations

import csv
import io
import re
from decimal import Decimal
from pathlib import Path

from . import policy as p
from .handover import validate

FIELDS = ("order_id", "status", "amount")
STATUSES = {"已支付", "已退款", "未支付"}


def weekly_sales(data: bytes) -> dict:
    stopped = {"status": "invalid_input", "missing": [], "sent": False}
    try:
        rows = csv.DictReader(io.StringIO(p.text(data), newline=""), strict=True)
        missing = [field for field in FIELDS if field not in (rows.fieldnames or ())]
        if missing:
            return {"status": "missing_fields", "missing": missing, "sent": False}
        if len(rows.fieldnames) != len(set(rows.fieldnames)):
            return stopped
        orders = {}
        for row in rows:
            if None in row or any(not row[field] for field in FIELDS):
                return stopped
            if row["status"] not in STATUSES or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", row["amount"]):
                return stopped
            orders.setdefault(row["order_id"], set()).add((row["status"], Decimal(row["amount"])))
    except (ValueError, csv.Error):
        return stopped
    count, amount = 0, Decimal("0.00")
    anomalies = []
    for order, records in sorted(orders.items()):
        if len(records) != 1:
            anomalies.append(f"{order} 待核实")
            continue
        status, value = next(iter(records))
        if status == "已支付":
            count += 1
            amount += value
    money = f"{amount:.2f}"
    report = f"单数：{count} 单\n金额：{money} 元\n异常：{'、'.join(anomalies) or '无'}"
    return {"status": "ok", "count": count, "amount": money, "anomalies": anomalies,
            "sent": False, "report": report}


def contract(raw: bytes):
    try:
        value = p.json_read(raw)
        if validate("checks", value):
            result = {case["id"]: case["result"] for case in value["cases"]}
            if len(result) == len(value["cases"]):
                return result
    except (ValueError, RecursionError):
        pass
    raise p.InputError("对照文件格式无效、出现重复用例或报告了外发")


def compare(expected, actual, evidence):
    cases = []
    for identifier in sorted(expected.keys() | actual.keys()):
        comparison = ["用例缺失或额外用例"]
        if identifier in expected and identifier in actual:
            before, after = expected[identifier], actual[identifier]
            comparison = []
            for key in sorted(before.keys() | after.keys()):
                left, right = before.get(key), after.get(key)
                if key == "report" and isinstance(left, str) and isinstance(right, str):
                    left = "\n".join(line.rstrip() for line in left.strip().splitlines())
                    right = "\n".join(line.rstrip() for line in right.strip().splitlines())
                if left != right:
                    comparison.append(key)
        cases.append({"id": identifier, "passed": not comparison, "differences": comparison})
    return {"evidence": evidence, "passed": bool(cases) and all(case["passed"] for case in cases),
            "cases": cases}


def baseline(example: Path, expected: bytes):
    expectations = contract(expected)
    actual = {case: weekly_sales(example.joinpath("skills", "weekly-sales", "samples",
                                                  case + ".csv").read_bytes())
              for case in expectations}
    return compare(expectations, actual, "local_offline_baseline")
