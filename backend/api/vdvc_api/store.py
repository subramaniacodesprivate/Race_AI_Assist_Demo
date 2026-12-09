"""DynamoDB single-table access.

Items (partition key "pk"):
  CMD#<cmd_id>        command sent by the backend (written here)
  ACK#<cmd_id>        latest acknowledgement (written by the IoT rule on vdvc/v1/+/ack)
  STATE#<ccu_id>      latest ESP-reported state (written by the IoT rule on vdvc/v1/+/state)
  SEQ#<ccu_id>        atomic counter for the CAN sequence id
  PENDING#<user>      a safety-relevant command waiting for the driver's confirmation
  LAST#<user>#<ccu>   last command id of a user, for "cancel"
All items carry a "ttl" attribute (epoch seconds) so the table cleans itself up.
"""

from __future__ import annotations

import json
import os
import time
from decimal import Decimal

import boto3

_table = None


def table():
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _table


def plain(obj):
    """Convert DynamoDB Decimals back to int/float."""
    if isinstance(obj, list):
        return [plain(v) for v in obj]
    if isinstance(obj, dict):
        return {k: plain(v) for k, v in obj.items()}
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    return obj


def _ttl(seconds: int) -> int:
    return int(time.time()) + seconds


def next_seq(ccu_id: str) -> int:
    resp = table().update_item(
        Key={"pk": f"SEQ#{ccu_id}"},
        UpdateExpression="ADD n :one",
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    n = int(resp["Attributes"]["n"])
    return ((n - 1) % 255) + 1


def get_state(ccu_id: str) -> dict | None:
    item = table().get_item(Key={"pk": f"STATE#{ccu_id}"}).get("Item")
    return plain(item) if item else None


def put_command(cmd_id: str, owner: str, ccu_id: str, record: dict) -> None:
    item = {"pk": f"CMD#{cmd_id}", "owner": owner, "ccu_id": ccu_id, "ttl": _ttl(86400), **record}
    table().put_item(Item=json.loads(json.dumps(item), parse_float=Decimal))
    table().put_item(Item={"pk": f"LAST#{owner}#{ccu_id}", "cmd_id": cmd_id, "ttl": _ttl(3600)})


def get_command(cmd_id: str) -> tuple[dict | None, dict | None]:
    cmd = table().get_item(Key={"pk": f"CMD#{cmd_id}"}).get("Item")
    ack = table().get_item(Key={"pk": f"ACK#{cmd_id}"}).get("Item")
    return (plain(cmd) if cmd else None, plain(ack) if ack else None)


def last_command(owner: str, ccu_id: str) -> str | None:
    item = table().get_item(Key={"pk": f"LAST#{owner}#{ccu_id}"}).get("Item")
    return item["cmd_id"] if item else None


def put_pending(owner: str, record: dict, seconds: int = 20) -> None:
    item = {"pk": f"PENDING#{owner}", "ttl": _ttl(seconds), "expires_at": int(time.time()) + seconds, **record}
    table().put_item(Item=json.loads(json.dumps(item), parse_float=Decimal))


def pop_pending(owner: str) -> dict | None:
    resp = table().delete_item(Key={"pk": f"PENDING#{owner}"}, ReturnValues="ALL_OLD")
    item = resp.get("Attributes")
    if not item or int(item.get("expires_at", 0)) < time.time():
        return None
    return plain(item)
