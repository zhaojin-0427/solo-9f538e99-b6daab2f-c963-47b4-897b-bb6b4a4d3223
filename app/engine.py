"""错发撤分核对核心逻辑（无 Web 依赖，可独立单测）。

业务规则
--------
* 两份六人轮序（应执行 / 实际使用）均从片段起始时的一号位排起，
  按位置 0..5 循环；本队每"接过一次发球权"（side-out）轮转一位。
* 胜方得 1 分并发下一球。
* 错发：本队发球回合中，实际发球员与应执行发球员不一致。
* 首次错发发生在某记分段球 k 或叫停球（编号 N+1，N=已记分回合数）。
* 撤分数 = 本队自第 k 球起（含 k）在记分段内得到的原分之和；
  叫停球本身不记原分。
* 仅当所有与录入线索相容的推演中"首错球号"与"撤分数"都唯一时，
  才给出改判比分（本队减撤分、对方加 1）；有歧义标待复核；
  无任何相容推演则线索冲突，保留录入、撤下旧结论。
"""
from __future__ import annotations

from dataclasses import dataclass

OUR = "our"
OPP = "opp"


@dataclass(frozen=True)
class Candidate:
    first_wrong_ball: int          # 1..N 为记分段球号；N+1 表示叫停球
    withdraw: int                  # 应撤本队原分
    paths: int                     # 支持该结论的推演路径数


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_payload(payload: dict):
    """返回 (规范化数据, 错误列表)。错误非空时数据为 None。"""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return None, ["请求数据格式错误"]

    expected = [str(x).strip() for x in (payload.get("expected_order") or [])]
    actual = [str(x).strip() for x in (payload.get("actual_order") or [])]
    if len(expected) != 6 or any(not x for x in expected):
        errors.append("应执行轮序必须完整填写六个发球员（从一号位排起）")
    if len(actual) != 6 or any(not x for x in actual):
        errors.append("实际使用轮序必须完整填写六个发球员（从一号位排起）")
    if not errors:
        if len(set(expected)) != 6:
            errors.append("应执行轮序中存在重名球员")
        if len(set(actual)) != 6:
            errors.append("实际使用轮序中存在重名球员")
        if not errors and set(expected) != set(actual):
            errors.append("两份轮序必须由相同的六名球员组成（仅次序可不同）")

    def _score(prefix):
        our = payload.get(prefix + "_our")
        opp = payload.get(prefix + "_opp")
        if not (_is_int(our) and _is_int(opp)):
            errors.append(("起始" if prefix == "start" else "截止") + "比分必须为整数")
            return None
        if our < 0 or opp < 0:
            errors.append(("起始" if prefix == "start" else "截止") + "比分不能为负")
            return None
        return our, opp

    start = _score("start")
    end = _score("end")
    if start and end:
        if end[0] < start[0] or end[1] < start[1]:
            errors.append("截止比分不能低于起始比分")
        if end[0] >= 24 or end[1] >= 24:
            errors.append("仅处理常规局：叫停前两队比分均须低于 24 分")

    first_server = payload.get("first_server")
    if first_server not in (OUR, OPP):
        errors.append("须选择片段首球发球方（本队/对方）")

    rallies = payload.get("rallies") or []
    if not isinstance(rallies, list):
        errors.append("逐球录入格式错误")
        rallies = []

    norm_rallies = []
    for i, row in enumerate(rallies, start=1):
        if not isinstance(row, dict):
            errors.append(f"第 {i} 球数据格式错误")
            continue
        winner = (row.get("winner") or "").strip()
        server = (str(row.get("server") or "")).strip()
        if winner not in ("", OUR, OPP):
            errors.append(f"第 {i} 球胜方取值非法")
        if server and (not actual or server not in actual):
            errors.append(f"第 {i} 球看到的本队发球员“{server}”不在实际轮序名单内")
        norm_rallies.append({"winner": winner, "server": server})

    stoppage_server = (str(payload.get("stoppage_server") or "")).strip()
    if stoppage_server and (not actual or stoppage_server not in actual):
        errors.append(f"叫停球发球员“{stoppage_server}”不在实际轮序名单内")

    if errors or not start or not end or first_server not in (OUR, OPP):
        return None, errors

    n_rallies = (end[0] - start[0]) + (end[1] - start[1])
    if n_rallies != len(norm_rallies):
        errors.append(
            f"已记分回合数应为 {n_rallies}（起止比分差），实际录入 {len(norm_rallies)} 球"
        )
    if n_rallies > 40:
        errors.append("片段最多包含 40 个已记分回合")

    if errors:
        return None, errors

    data = {
        "expected": expected,
        "actual": actual,
        "start_our": start[0],
        "start_opp": start[1],
        "end_our": end[0],
        "end_opp": end[1],
        "first_server": first_server,
        "rallies": norm_rallies,
        "stoppage_server": stoppage_server,
        "n": n_rallies,
        "total_our": end[0] - start[0],
    }
    return data, []


def _run_dp(data: dict, k: int):
    """枚举首错球为 k 时所有相容推演。

    k 取值 1..n（记分段球号）或 n+1（叫停球）。
    状态：(发球方, 累计轮转次数, 本队累计胜分, 第 k 球前本队胜分)
    返回终止状态集合（已通过叫停球校验）。
    """
    n = data["n"]
    total_our = data["total_our"]
    expected = data["expected"]
    actual = data["actual"]
    rallies = data["rallies"]

    states = {(data["first_server"], 0, 0, 0)}
    for i in range(1, n + 1):
        clue_w = rallies[i - 1]["winner"]
        clue_s = rallies[i - 1]["server"]
        nxt = set()
        for side, rot, our_wins, our_pre in states:
            rot_idx = rot % 6
            # 看到的本队发球员线索校验
            if clue_s:
                if side != OUR or actual[rot_idx] != clue_s:
                    continue
            is_wrong = side == OUR and actual[rot_idx] != expected[rot_idx]
            if is_wrong and i < k:
                continue  # 首错球 k 之前不允许出现错发
            if i == k and k <= n and (side != OUR or not is_wrong):
                continue  # 首错球（记分段内）必须确实是本队错发
            for winner in ((clue_w,) if clue_w else (OUR, OPP)):
                n_side, n_rot = side, rot
                if winner == OUR:
                    n_wins = our_wins + 1
                    if n_wins > total_our:
                        continue
                    if side == OPP:
                        # 本队接过发球权：得分并轮转一位后发球
                        n_side, n_rot = OUR, rot + 1
                else:
                    n_wins = our_wins
                    if side == OUR:
                        # 对方接过发球权
                        n_side, n_rot = OPP, rot + 1
                n_pre = our_pre + (1 if (winner == OUR and i < k) else 0)
                nxt.add((n_side, n_rot, n_wins, n_pre))
        states = nxt
        if not states:
            return set()

    survivors = set()
    for side, rot, our_wins, our_pre in states:
        if our_wins != total_our or side != OUR:
            continue  # 叫停球必须由本队发球
        rot_idx = rot % 6
        actual_server = actual[rot_idx]
        if data["stoppage_server"] and actual_server != data["stoppage_server"]:
            continue
        if actual_server == expected[rot_idx]:
            continue  # 只考虑叫停时本队确实错发的记法
        survivors.add((rot, our_pre))
    return survivors


def _reconstruct(data: dict, k: int):
    """重跑带父指针的 DP，返回一条完整推演用于展示。"""
    n = data["n"]
    total_our = data["total_our"]
    expected = data["expected"]
    actual = data["actual"]
    rallies = data["rallies"]

    states = {(data["first_server"], 0, 0, 0): None}
    parents = []
    for i in range(1, n + 1):
        clue_w = rallies[i - 1]["winner"]
        clue_s = rallies[i - 1]["server"]
        nxt = {}
        for (side, rot, our_wins, our_pre) in states:
            rot_idx = rot % 6
            if clue_s and (side != OUR or actual[rot_idx] != clue_s):
                continue
            is_wrong = side == OUR and actual[rot_idx] != expected[rot_idx]
            if is_wrong and i < k:
                continue
            if i == k and k <= n and (side != OUR or not is_wrong):
                continue
            for winner in ((clue_w,) if clue_w else (OUR, OPP)):
                n_side, n_rot = side, rot
                if winner == OUR:
                    n_wins = our_wins + 1
                    if n_wins > total_our:
                        continue
                    if side == OPP:
                        n_side, n_rot = OUR, rot + 1
                else:
                    n_wins = our_wins
                    if side == OUR:
                        n_side, n_rot = OPP, rot + 1
                n_pre = our_pre + (1 if (winner == OUR and i < k) else 0)
                key = (n_side, n_rot, n_wins, n_pre)
                if key not in nxt:
                    nxt[key] = ((side, rot, our_wins, our_pre), winner)
        parents.append(nxt)
        states = {key: val for key, val in nxt.items()}

    target = None
    for side, rot, our_wins, our_pre in states:
        if our_wins != total_our or side != OUR:
            continue
        rot_idx = rot % 6
        actual_server = actual[rot_idx]
        if data["stoppage_server"] and actual_server != data["stoppage_server"]:
            continue
        if actual_server == expected[rot_idx]:
            continue  # 叫停时必须确实错发
        target = (side, rot, our_wins, our_pre)
        break
    if target is None:
        return None

    trace = []
    cur = target
    for i in range(n, 0, -1):
        prev, winner = parents[i - 1][cur]
        side, rot, _, _ = prev
        rot_idx = rot % 6
        trace.append({
            "ball": i,
            "serve_side": side,
            "expected_server": expected[rot_idx] if side == OUR else None,
            "actual_server": actual[rot_idx] if side == OUR else None,
            "wrong": side == OUR and actual[rot_idx] != expected[rot_idx],
            "winner": winner,
        })
        cur = prev
    trace.reverse()

    side, rot, _, _ = target
    rot_idx = rot % 6
    trace.append({
        "ball": n + 1,
        "serve_side": OUR,
        "expected_server": expected[rot_idx],
        "actual_server": actual[rot_idx],
        "wrong": actual[rot_idx] != expected[rot_idx],
        "winner": None,
        "stoppage": True,
    })
    return trace


def _fold_survivors(data: dict, k: int, pair_paths: dict) -> None:
    """把首错球 k 的相容终止状态并入 (首错球号, 撤分数) -> 推演路径数。"""
    survivors = _run_dp(data, k)
    for _rot, our_pre in survivors:
        withdraw = data["total_our"] - our_pre
        pair = (k, withdraw)
        pair_paths[pair] = pair_paths.get(pair, 0) + 1


def _enumerate_candidates(data: dict) -> list[Candidate]:
    """全量枚举所有相容推演，返回全部候选（首错球号, 撤分数, 路径数）。"""
    candidates: list[Candidate] = []
    for k in range(1, data["n"] + 2):  # 1..n 记分段，n+1 叫停球
        pair_paths: dict = {}
        _fold_survivors(data, k, pair_paths)
        for (ball, withdraw), paths in sorted(pair_paths.items()):
            candidates.append(Candidate(ball, withdraw, paths))
    return candidates


def _base_result(data: dict, candidates: list[Candidate], early_stopped: bool) -> dict:
    return {
        "status": "conflict",
        "errors": [],
        "candidates": [c.__dict__ for c in candidates],
        "early_stopped": early_stopped,
        "n_rallies": data["n"],
        "start": {"our": data["start_our"], "opp": data["start_opp"]},
        "end": {"our": data["end_our"], "opp": data["end_opp"]},
        "corrected": None,
    }


def _conclude(data: dict, candidates: list[Candidate], early_stopped: bool,
              with_trace: bool) -> dict:
    """按候选数量给结论：无候选冲突、唯一可改判、多组待复核。"""
    result = _base_result(data, candidates, early_stopped)
    if with_trace:
        result["trace"] = None

    if not candidates:
        result["status"] = "conflict"
        result["errors"] = [
            "录入线索互相冲突：不存在任何相容的发球轮转与胜方组合，"
            "保留录入内容并撤下旧结论，请人工复核原始记录。"
        ]
        return result

    distinct_balls = {c.first_wrong_ball for c in candidates}
    distinct_withdraw = {c.withdraw for c in candidates}
    if len(distinct_balls) == 1 and len(distinct_withdraw) == 1:
        chosen = candidates[0]
        result["status"] = "ok"
        result["corrected"] = {
            "our": data["end_our"] - chosen.withdraw,
            "opp": data["end_opp"] + 1,
        }
        if with_trace:
            result["trace"] = _reconstruct(data, chosen.first_wrong_ball)
    else:
        result["status"] = "review"
        result["errors"] = [
            "存在多种相容推演，首错球号或撤分数不唯一，标记为待复核。"
        ]
    return result


def analyze_summary(payload: dict) -> dict:
    """首轮推演：找到两组不同且相容的（首错球号, 撤分数）即提前停算。

    与 analyze 的区别：不做逐球补算（响应不含 trace），待复核时只带
    触发停算的候选；是否唯一/冲突仍须跑完全部首错球号才能证实。
    """
    data, errors = validate_payload(payload)
    if errors:
        return {
            "status": "error", "errors": errors, "candidates": [],
            "early_stopped": False,
        }

    pair_paths: dict = {}
    early_stopped = False
    for k in range(1, data["n"] + 2):  # 1..n 记分段，n+1 叫停球
        _fold_survivors(data, k, pair_paths)
        if len(pair_paths) >= 2:
            early_stopped = True
            break

    candidates = [
        Candidate(ball, withdraw, paths)
        for (ball, withdraw), paths in sorted(pair_paths.items())
    ]
    return _conclude(data, candidates, early_stopped, with_trace=False)


def analyze_detail(payload: dict) -> dict:
    """详情补算：按得出该结论的那次录入，全量枚举并（可改判时）补一条逐球推演。"""
    data, errors = validate_payload(payload)
    if errors:
        return {
            "status": "error", "errors": errors, "candidates": [],
            "early_stopped": False, "trace": None,
        }
    return _conclude(data, _enumerate_candidates(data), False, with_trace=True)


def analyze(payload: dict) -> dict:
    """主入口：校验并枚举所有相容推演，一次返回完整核对结论（含逐球推演）。"""
    data, errors = validate_payload(payload)
    if errors:
        # 完整接口保持历史响应形状：不附带两阶段才有的 early_stopped 字段
        return {"status": "error", "errors": errors, "candidates": []}
    result = _conclude(data, _enumerate_candidates(data), False, with_trace=True)
    result.pop("early_stopped", None)
    return result
