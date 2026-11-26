#!/usr/bin/env python3
"""端到端试跑：复测 -> 旧版确认被拒 -> 新版确认 -> 撤销 -> 缺测/冲突撤旧提示。

只用 Python 标准库，可对 `docker compose up` 后的服务直接运行：
    python3 demo/demo.py
    python3 demo/demo.py --base-url http://127.0.0.1:8000

脚本开头会调用 POST /admin/reset 清空旧演示数据（需 ALLOW_RESET=1，
随仓库的 docker-compose.yml 已默认打开）。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

PASS = 0
FAIL = 0


def call(base: str, method: str, path: str, body=None):
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = raw
        return e.code, payload
    except urllib.error.URLError as e:
        print(f"!! 连不上服务 {base}：{e}")
        print("   请先 `docker compose up --build` 或启动 uvicorn。")
        sys.exit(2)


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name} {detail}")


def show(title: str, payload, max_len: int = 1800) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if len(text) > max_len:
        text = text[:max_len] + "\n  ...（已截断）"
    print(f"\n—— {title} ——\n{text}")


def changes_map(resp_json):
    return {c["meter_no"]: c["version"] for c in (resp_json or {}).get("supply_changes", [])}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    print(f"=== 0. 重置演示数据（{base}）===")
    status, body = call(base, "POST", "/admin/reset")
    if status == 403:
        s2, arc = call(base, "GET", "/archive")
        if s2 == 200:
            print("重置接口关闭且已有档案数据，为避免污染请用 ALLOW_RESET=1 重启，")
            print("或 `docker compose down -v` 后重新 up。")
            return 2
        print("  重置接口关闭，但库为空，继续。")
    else:
        check("重置成功", status == 200, f"status={status} {body}")

    print("\n=== 1. 健康检查 + 建档：ZK-DEMO / Au / 3 米 ===")
    status, _ = call(base, "GET", "/health")
    check("GET /health = 200", status == 200, f"status={status}")

    status, arc = call(base, "POST", "/archive", {
        "hole_code": "ZK-DEMO", "indicator_code": "Au", "total_depth_m": 3,
    })
    check("建档 201", status == 201, f"status={status} {arc}")
    show("档案", arc)

    print("\n=== 2. 新增原测化验（厘米，[起,止)）===")
    cases = [
        ("S1", 0, 100, 2.0, "original", {1: 1}),
        ("S2A", 100, 150, 4.0, "original", {2: 1}),
        ("S2B", 150, 200, 6.0, "original", {2: 2}),
        ("S3", 200, 300, 4.0, "original", {3: 1}),
    ]
    for seg, s, e, g, kind, expect in cases:
        status, body = call(base, "POST", "/assays", {
            "seg_no": seg, "start_cm": s, "end_cm": e, "grade": g, "kind": kind,
        })
        check(f"新增 {seg} [{s},{e}) grade={g} -> 201", status == 201, str(body))
        check(f"{seg} 触发换版 {expect}", changes_map(body) == expect,
              f"实际 {changes_map(body)}")

    status, pending = call(base, "GET", "/supply/pending")
    check("当前 3 个米段待处理", pending["count"] == 3, f"count={pending.get('count')}")
    show("待处理列表（首次供数内容）", pending)

    _, m1 = call(base, "GET", "/supply/meters/1")
    m1_v1 = m1["version"]
    check("米1 首版 v1 / grade 2.0", m1_v1 == 1 and m1["grade"] == 2.0, str(m1))

    print("\n=== 3. 复测：新增 S1R 覆盖同一米，grade=3.0（retest 优先）===")
    status, body = call(base, "POST", "/assays", {
        "seg_no": "S1R", "start_cm": 0, "end_cm": 100,
        "grade": 3.0, "kind": "retest",
    })
    check("复测新增 201", status == 201, str(body))
    check("只有米1换 v2", changes_map(body) == {1: 2}, str(changes_map(body)))

    _, m1 = call(base, "GET", "/supply/meters/1")
    check("米1 采用复测 S1R、grade=3.0、仍待处理 v2",
          m1["version"] == 2 and m1["grade"] == 3.0
          and m1["adopted"][0]["seg_no"] == "S1R" and m1["pending"] is True,
          str(m1))

    print("\n=== 4. 迟到的旧版确认：拿 v1 来确认，必须被拒且不能清掉 v2 ===")
    status, stale = call(base, "POST", "/supply/meters/1/confirm", {"version": m1_v1})
    show("旧版 v1 确认响应", stale)
    check("旧版确认返回 409 / stale_version",
          status == 409 and stale["detail"]["code"] == "stale_version",
          f"status={status} {stale}")

    _, m1_after = call(base, "GET", "/supply/meters/1")
    check("拒绝后米1 仍是 v2 待处理",
          m1_after["pending"] is True and m1_after["pending_version"] == 2,
          str(m1_after))

    print("\n=== 5. 新版 v2 确认 -> 待处理清除；重复确认幂等 ===")
    status, ok = call(base, "POST", "/supply/meters/1/confirm", {"version": 2})
    check("确认 v2 成功", status == 200 and ok["status"] == "confirmed", str(ok))
    status, again = call(base, "POST", "/supply/meters/1/confirm", {"version": 2})
    check("重复确认 v2 -> already_confirmed",
          status == 200 and again["status"] == "already_confirmed", str(again))
    status, stale2 = call(base, "POST", "/supply/meters/1/confirm", {"version": 1})
    check("此时迟到的 v1 仍为 409", status == 409, str(stale2))

    print("\n=== 6. 更正：S2B 品位 6 -> 8，米2 加权 5.0 -> 6.0 并换 v3 ===")
    status, body = call(base, "PUT", "/assays/S2B", {"grade": 8.0})
    check("更正 200", status == 200, str(body))
    check("米2 换 v3", changes_map(body) == {2: 3}, str(changes_map(body)))
    _, m2 = call(base, "GET", "/supply/meters/2")
    check("米2 grade=6.0", m2["grade"] == 6.0, str(m2.get("grade")))
    show("米2 最新内容（注意采用样段与计入区间）", m2)

    print("\n=== 7. 撤销复测 S1R：回落到 S1，内容相对 v2 又变 -> v3 重新待处理 ===")
    status, body = call(base, "POST", "/assays/S1R/cancel", {"reason": "复测流程作废"})
    check("撤销 S1R 200", status == 200, str(body))
    check("米1 换 v3", changes_map(body) == {1: 3}, str(changes_map(body)))
    _, m1 = call(base, "GET", "/supply/meters/1")
    check("回落到 S1 / grade 2.0 / v3 待处理",
          m1["grade"] == 2.0 and m1["version"] == 3 and m1["pending"] is True, str(m1))

    print("\n=== 8. 撤销原测 S1：整米缺测 -> v4 异常，提示撤下旧值 ===")
    status, body = call(base, "POST", "/assays/S1/cancel")
    check("撤销 S1 200", status == 200, str(body))
    check("米1 换 v4", changes_map(body) == {1: 4}, str(changes_map(body)))
    _, m1 = call(base, "GET", "/supply/meters/1")
    check("米1 abnormal / missing=[0,100) / withdraw_old_value",
          m1["status"] == "abnormal"
          and [m1["missing"][0]["start_cm"], m1["missing"][0]["end_cm"]] == [0, 100]
          and m1["action"] == "withdraw_old_value",
          str(m1))
    show("米1 异常供数内容（撤旧提示）", m1)

    print("\n=== 9. 冲突：在米3 加两条互相打架的复测 R3A/R3B ===")
    call(base, "POST", "/assays", {
        "seg_no": "R3A", "start_cm": 220, "end_cm": 260, "grade": 9.0, "kind": "复测"})
    status, body = call(base, "POST", "/assays", {
        "seg_no": "R3B", "start_cm": 240, "end_cm": 280, "grade": 7.0, "kind": "retest"})
    check("两条复测新增均成功", status == 201, str(body))
    _, m3 = call(base, "GET", "/supply/meters/3")
    check("米3 abnormal 且冲突区间 [240,260)",
          m3["status"] == "abnormal" and len(m3["conflicts"]) == 1
          and [m3["conflicts"][0]["start_cm"], m3["conflicts"][0]["end_cm"]] == [240, 260],
          str(m3))
    show("米3 冲突内容（含并列最高的候选样段）", m3)

    print("\n=== 10. 最终待处理清单：哪几米重导、哪几米撤旧，各是第几版 ===")
    _, pending = call(base, "GET", "/supply/pending")
    for it in pending["items"]:
        if it["status"] == "ok":
            print(f"  · 米{it['meter_no']} v{it['version']} 【重导】"
                  f" grade={it['grade']} {it['indicator_code']}")
        else:
            miss = [(x["start_cm"], x["end_cm"]) for x in it["missing"]]
            conf = [(x["start_cm"], x["end_cm"]) for x in it["conflicts"]]
            print(f"  · 米{it['meter_no']} v{it['version']} 【撤下旧值】"
                  f" missing={miss} conflict={conf}")
    check("最终待处理为 米1(v4异常)/米2(v3)/米3(v3异常)",
          [(i["meter_no"], i["version"]) for i in pending["items"]] ==
          [(1, 4), (2, 3), (3, 3)],
          str([(i["meter_no"], i["version"]) for i in pending["items"]]))

    print(f"\n========== 结果：{PASS} 通过，{FAIL} 失败 ==========")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
