"""业务服务层：化验变动与供数版本在同一个 SQLite 事务内生效。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import HTTPException

from .domain import build_meter_content, content_hash
from .schemas import ArchiveIn, AssayCorrectionIn, AssayIn, CancelIn, ConfirmIn


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def _err(status_code: int, code: str, message: str, **extra: Any) -> HTTPException:
    detail: dict[str, Any] = {"code": code, "message": message}
    detail.update(extra)
    return HTTPException(status_code=status_code, detail=detail)


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def assay_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    from .domain import KIND_LABEL

    d = dict(row)
    d["kind_label"] = KIND_LABEL.get(d["kind"], d["kind"])
    return d


def require_archive(db: sqlite3.Connection) -> sqlite3.Row:
    row = db.execute("SELECT * FROM archive WHERE id = 1").fetchone()
    if row is None:
        raise _err(409, "archive_required", "尚未建档：请先调用 POST /archive 填写整米孔深")
    return row


def _validate_depth_bounds(start_cm: int, end_cm: int, archive: sqlite3.Row) -> None:
    depth_cm = int(archive["total_depth_m"]) * 100
    if end_cm > depth_cm:
        raise _err(
            422,
            "depth_out_of_hole",
            f"化验区间 [{start_cm}, {end_cm}) 超出孔深 0..{depth_cm} cm",
            depth_cm=depth_cm,
        )


def _write_revision(
    db: sqlite3.Connection,
    seg_no: str,
    op: str,
    snapshot: dict[str, Any],
    reason: str | None,
) -> None:
    db.execute(
        """INSERT INTO assay_revision(seg_no, op, snapshot_json, reason)
           VALUES (?, ?, ?, ?)""",
        (seg_no, op, json.dumps(snapshot, ensure_ascii=False), reason),
    )


# --------------------------------------------------------------------------- #
# 建档
# --------------------------------------------------------------------------- #
def create_archive(db: sqlite3.Connection, data: ArchiveIn) -> dict[str, Any]:
    db.execute("BEGIN IMMEDIATE")
    try:
        exists = db.execute("SELECT 1 FROM archive WHERE id = 1").fetchone()
        if exists:
            raise _err(
                409,
                "archive_exists",
                "本接口为单孔、单指标接口，档案已存在；不允许重复建档",
            )
        db.execute(
            """INSERT INTO archive(id, hole_code, indicator_code, total_depth_m)
               VALUES (1, ?, ?, ?)""",
            (data.hole_code, data.indicator_code, data.total_depth_m),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    row = db.execute("SELECT * FROM archive WHERE id = 1").fetchone()
    result = dict(row)
    result["depth_cm"] = data.total_depth_m * 100
    return result


def get_archive(db: sqlite3.Connection) -> dict[str, Any]:
    row = db.execute("SELECT * FROM archive WHERE id = 1").fetchone()
    if row is None:
        raise _err(404, "archive_not_found", "尚未建档")
    d = dict(row)
    d["depth_cm"] = int(d["total_depth_m"]) * 100
    return d


# --------------------------------------------------------------------------- #
# 供数内容重算与换版
# --------------------------------------------------------------------------- #
def recompute_all(
    db: sqlite3.Connection, archive: sqlite3.Row | None = None
) -> list[dict[str, Any]]:
    """对全部整米重算；只有规范化内容相对最新版发生变化时才追加新版本。

    必须在调用方已开启的事务中执行。返回本次新换版的米段。
    """
    if archive is None:
        archive = db.execute("SELECT * FROM archive WHERE id = 1").fetchone()
        if archive is None:
            return []

    depth_m = int(archive["total_depth_m"])
    active_rows = db.execute(
        "SELECT * FROM assay WHERE status = 'active' ORDER BY seg_no"
    ).fetchall()
    assays = [dict(r) for r in active_rows]

    changes: list[dict[str, Any]] = []
    for meter_no in range(1, depth_m + 1):
        content = build_meter_content(
            meter_no,
            assays,
            hole_code=archive["hole_code"],
            indicator_code=archive["indicator_code"],
        )
        new_hash = content_hash(content)

        latest = db.execute(
            "SELECT version, content_hash FROM supply_version WHERE meter_no = ? "
            "ORDER BY version DESC LIMIT 1",
            (meter_no,),
        ).fetchone()

        if latest is not None:
            if latest["content_hash"] == new_hash:
                continue  # 供数内容没变：不换版、不动待处理状态
            new_version = int(latest["version"]) + 1
        else:
            # 建档后尚未有任何版本：以“整米缺测”为隐式 v0 基线，
            # 仍等于基线（什么化验都没加）就不产生版本。
            baseline = build_meter_content(
                meter_no,
                [],
                hole_code=archive["hole_code"],
                indicator_code=archive["indicator_code"],
            )
            if content_hash(baseline) == new_hash:
                continue
            new_version = 1

        pretty = json.dumps(content, ensure_ascii=False, indent=2)
        db.execute(
            """INSERT INTO supply_version(meter_no, version, content_json,
                                          content_hash, change_note)
               VALUES (?, ?, ?, ?, ?)""",
            (meter_no, new_version, pretty, new_hash, "assay_change"),
        )
        # 新版本一律成为新的待处理版本；confirmed_version 保留不动。
        db.execute(
            """INSERT INTO meter_state(meter_no, latest_version, pending_version,
                                       confirmed_version, updated_at)
               VALUES (?, ?, ?, NULL, datetime('now'))
               ON CONFLICT(meter_no) DO UPDATE SET
                   latest_version  = excluded.latest_version,
                   pending_version = excluded.pending_version,
                   updated_at      = datetime('now')""",
            (meter_no, new_version, new_version),
        )
        changes.append(
            {
                "meter_no": meter_no,
                "version": new_version,
                "status": content["status"],
                "action": content["action"],
            }
        )
    return changes


# --------------------------------------------------------------------------- #
# 化验：新增 / 更正 / 撤销
# --------------------------------------------------------------------------- #
def add_assay(db: sqlite3.Connection, data: AssayIn) -> dict[str, Any]:
    archive = require_archive(db)
    _validate_depth_bounds(data.start_cm, data.end_cm, archive)

    db.execute("BEGIN IMMEDIATE")
    try:
        exists = db.execute(
            "SELECT 1 FROM assay WHERE seg_no = ?", (data.seg_no,)
        ).fetchone()
        if exists:
            raise _err(
                409,
                "seg_no_exists",
                f"样段号 {data.seg_no} 已存在；更正请用 PUT，撤销请用 cancel",
                seg_no=data.seg_no,
            )

        db.execute(
            """INSERT INTO assay(seg_no, start_cm, end_cm, grade, kind, status)
               VALUES (?, ?, ?, ?, ?, 'active')""",
            (data.seg_no, data.start_cm, data.end_cm, data.grade, data.kind),
        )
        row = db.execute("SELECT * FROM assay WHERE seg_no = ?", (data.seg_no,)).fetchone()
        _write_revision(db, data.seg_no, "add", assay_to_dict(row), reason=None)
        changes = recompute_all(db, archive)
        db.commit()
    except Exception:
        db.rollback()
        raise

    row = db.execute("SELECT * FROM assay WHERE seg_no = ?", (data.seg_no,)).fetchone()
    return {"assay": assay_to_dict(row), "supply_changes": changes}


def correct_assay(
    db: sqlite3.Connection, seg_no: str, data: AssayCorrectionIn
) -> dict[str, Any]:
    archive = require_archive(db)

    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute("SELECT * FROM assay WHERE seg_no = ?", (seg_no,)).fetchone()
        if row is None:
            raise _err(404, "seg_no_not_found", f"样段号 {seg_no} 不存在")
        if row["status"] == "canceled":
            raise _err(
                409,
                "seg_no_canceled",
                f"样段号 {seg_no} 已撤销，不能再更正；请用新的样段号重新化验/复测",
            )

        merged_start = data.start_cm if data.start_cm is not None else row["start_cm"]
        merged_end = data.end_cm if data.end_cm is not None else row["end_cm"]
        if merged_start >= merged_end:
            raise _err(
                422,
                "invalid_depth_range",
                f"更正后必须满足 start_cm < end_cm，得到 [{merged_start}, {merged_end})",
            )
        _validate_depth_bounds(merged_start, merged_end, archive)

        new_grade = data.grade if data.grade is not None else row["grade"]
        new_kind = data.kind if data.kind is not None else row["kind"]

        db.execute(
            """UPDATE assay
                  SET start_cm = ?, end_cm = ?, grade = ?, kind = ?,
                      updated_at = datetime('now')
                WHERE seg_no = ?""",
            (merged_start, merged_end, new_grade, new_kind, seg_no),
        )
        row = db.execute("SELECT * FROM assay WHERE seg_no = ?", (seg_no,)).fetchone()
        _write_revision(db, seg_no, "correct", assay_to_dict(row), reason=None)
        changes = recompute_all(db, archive)
        db.commit()
    except Exception:
        db.rollback()
        raise

    row = db.execute("SELECT * FROM assay WHERE seg_no = ?", (seg_no,)).fetchone()
    return {"assay": assay_to_dict(row), "supply_changes": changes}


def cancel_assay(
    db: sqlite3.Connection, seg_no: str, data: CancelIn | None = None
) -> dict[str, Any]:
    archive = require_archive(db)
    reason = data.reason if data is not None else None

    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute("SELECT * FROM assay WHERE seg_no = ?", (seg_no,)).fetchone()
        if row is None:
            raise _err(404, "seg_no_not_found", f"样段号 {seg_no} 不存在")

        if row["status"] == "canceled":
            # 幂等：重复撤销不产生新的供数版本。
            db.rollback()
            return {
                "assay": assay_to_dict(row),
                "supply_changes": [],
                "idempotent": True,
                "message": "该样段此前已是撤销状态",
            }

        db.execute(
            """UPDATE assay SET status = 'canceled', updated_at = datetime('now')
               WHERE seg_no = ?""",
            (seg_no,),
        )
        row = db.execute("SELECT * FROM assay WHERE seg_no = ?", (seg_no,)).fetchone()
        _write_revision(db, seg_no, "cancel", assay_to_dict(row), reason)
        changes = recompute_all(db, archive)
        db.commit()
    except Exception:
        db.rollback()
        raise

    row = db.execute("SELECT * FROM assay WHERE seg_no = ?", (seg_no,)).fetchone()
    return {"assay": assay_to_dict(row), "supply_changes": changes}


def list_assays(db: sqlite3.Connection, status_filter: str = "all") -> list[dict[str, Any]]:
    sql = "SELECT * FROM assay"
    params: tuple[Any, ...] = ()
    if status_filter in ("active", "canceled"):
        sql += " WHERE status = ?"
        params = (status_filter,)
    elif status_filter != "all":
        raise _err(422, "bad_status_filter", "status 只支持 all / active / canceled")
    sql += " ORDER BY seg_no"
    return [assay_to_dict(r) for r in db.execute(sql, params).fetchall()]


def get_assay(db: sqlite3.Connection, seg_no: str) -> dict[str, Any]:
    row = db.execute("SELECT * FROM assay WHERE seg_no = ?", (seg_no,)).fetchone()
    if row is None:
        raise _err(404, "seg_no_not_found", f"样段号 {seg_no} 不存在")
    return assay_to_dict(row)


# --------------------------------------------------------------------------- #
# 供数查询与确认
# --------------------------------------------------------------------------- #
def _version_item(row: sqlite3.Row) -> dict[str, Any]:
    content = json.loads(row["content_json"])
    content["version"] = row["version"]
    content["published_at"] = row["created_at"]
    return content


def _baseline_item(meter_no: int, archive: sqlite3.Row) -> dict[str, Any]:
    return build_meter_content(
        meter_no,
        [],
        hole_code=archive["hole_code"],
        indicator_code=archive["indicator_code"],
    )


def _check_meter(db: sqlite3.Connection, meter_no: int) -> sqlite3.Row:
    archive = require_archive(db)
    depth_m = int(archive["total_depth_m"])
    if not (1 <= meter_no <= depth_m):
        raise _err(
            404,
            "meter_not_found",
            f"米段号 {meter_no} 超出档案范围 1..{depth_m}",
            meter_no=meter_no,
            total_depth_m=depth_m,
        )
    return archive


def list_pending(db: sqlite3.Connection) -> dict[str, Any]:
    archive = require_archive(db)
    rows = db.execute(
        """SELECT v.*
             FROM meter_state s
             JOIN supply_version v
               ON v.meter_no = s.meter_no AND v.version = s.pending_version
            WHERE s.pending_version IS NOT NULL
            ORDER BY s.meter_no"""
    ).fetchall()
    items = [_version_item(r) for r in rows]
    return {"hole_code": archive["hole_code"],
            "indicator_code": archive["indicator_code"],
            "count": len(items), "items": items}


def get_meter(db: sqlite3.Connection, meter_no: int) -> dict[str, Any]:
    archive = _check_meter(db, meter_no)
    state = db.execute(
        "SELECT * FROM meter_state WHERE meter_no = ?", (meter_no,)
    ).fetchone()

    if state is None or state["latest_version"] == 0:
        item = _baseline_item(meter_no, archive)
        item.update(
            version=0,
            pending=False,
            pending_version=None,
            confirmed_version=None,
        )
        return item

    row = db.execute(
        "SELECT * FROM supply_version WHERE meter_no = ? AND version = ?",
        (meter_no, state["latest_version"]),
    ).fetchone()
    item = _version_item(row)
    item.update(
        pending=state["pending_version"] is not None,
        pending_version=state["pending_version"],
        confirmed_version=state["confirmed_version"],
    )
    return item


def list_meters(db: sqlite3.Connection) -> dict[str, Any]:
    archive = require_archive(db)
    depth_m = int(archive["total_depth_m"])
    items = [get_meter(db, n) for n in range(1, depth_m + 1)]
    pending_count = sum(1 for i in items if i["pending"])
    return {
        "hole_code": archive["hole_code"],
        "indicator_code": archive["indicator_code"],
        "total_depth_m": depth_m,
        "meter_count": len(items),
        "pending_count": pending_count,
        "items": items,
    }


def list_versions(db: sqlite3.Connection, meter_no: int) -> dict[str, Any]:
    _check_meter(db, meter_no)
    state = db.execute(
        "SELECT * FROM meter_state WHERE meter_no = ?", (meter_no,)
    ).fetchone()
    rows = db.execute(
        "SELECT * FROM supply_version WHERE meter_no = ? ORDER BY version DESC",
        (meter_no,),
    ).fetchall()
    items = []
    for r in rows:
        item = _version_item(r)
        item["is_pending"] = bool(
            state is not None and state["pending_version"] == r["version"]
        )
        items.append(item)
    return {
        "meter_no": meter_no,
        "latest_version": state["latest_version"] if state else 0,
        "pending_version": state["pending_version"] if state else None,
        "versions": items,
    }


def confirm_meter(
    db: sqlite3.Connection, meter_no: int, data: ConfirmIn
) -> dict[str, Any]:
    _check_meter(db, meter_no)
    version = data.version

    db.execute("BEGIN IMMEDIATE")
    try:
        state = db.execute(
            "SELECT * FROM meter_state WHERE meter_no = ?", (meter_no,)
        ).fetchone()

        if state is None or state["latest_version"] == 0:
            raise _err(
                409,
                "nothing_to_confirm",
                f"米段 {meter_no} 还没有任何供数版本，无法确认 version={version}",
                meter_no=meter_no,
            )

        latest = int(state["latest_version"])
        pending = state["pending_version"]

        # 只有“该米当前待处理版号 == 请求版号”时才清除待处理。
        if pending is not None and int(pending) == version:
            cur = db.execute(
                """UPDATE meter_state
                      SET pending_version = NULL,
                          confirmed_version = ?,
                          updated_at = datetime('now')
                    WHERE meter_no = ? AND pending_version = ?""",
                (version, meter_no, version),
            )
            if cur.rowcount != 1:  # 并发下被别人抢先处理
                raise _err(409, "confirm_race", "确认未生效，请刷新待处理列表后重试")
            db.commit()
            return {
                "meter_no": meter_no,
                "confirmed_version": version,
                "latest_version": latest,
                "pending_version": None,
                "status": "confirmed",
                "message": f"米段 {meter_no} 的第 {version} 版已确认，待处理清除",
            }

        # 其余情况一律不改状态，事务回滚（本就没有写入）。
        db.rollback()

        if pending is None and version == latest:
            return {
                "meter_no": meter_no,
                "confirmed_version": version,
                "latest_version": latest,
                "pending_version": None,
                "status": "already_confirmed",
                "message": f"米段 {meter_no} 的第 {version} 版此前已确认（幂等返回）",
            }

        if version < latest:
            raise _err(
                409,
                "stale_version",
                f"迟到的旧版确认（version={version}）不能清除新版："
                f"米段 {meter_no} 当前最新版为 v{latest}、待处理版为 v{pending}",
                meter_no=meter_no,
                confirmed_version=version,
                latest_version=latest,
                pending_version=pending,
            )

        raise _err(
            409,
            "unknown_version",
            f"米段 {meter_no} 不存在 version={version}（最新 v{latest}）",
            meter_no=meter_no,
            latest_version=latest,
            pending_version=pending,
        )
    except Exception:
        # 已 rollback 的分支再次 rollback 无害；保证任何意外都不留半截状态。
        try:
            db.rollback()
        except sqlite3.Error:
            pass
        raise


# --------------------------------------------------------------------------- #
# 演示用重置
# --------------------------------------------------------------------------- #
def reset_all(db: sqlite3.Connection) -> dict[str, Any]:
    db.execute("BEGIN IMMEDIATE")
    try:
        for table in (
            "assay_revision",
            "supply_version",
            "meter_state",
            "assay",
            "archive",
        ):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM sqlite_sequence WHERE name IN "
                   "('assay_revision')")
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"status": "reset", "message": "已清空档案、化验与供数版本（仅演示用）"}
