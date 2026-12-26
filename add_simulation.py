"""Independent A2 scale-in observation. Never mutate the primary fill or its protection."""


def _candidate(row, q, ts, price, sign, slip, previous):
    import model_tracking as mt

    operation = row.get("計畫來源") in ("指數操作計畫", "選擇權操作計畫")
    permission, direction, at = (
        ("進場許可", "許可方向", "進場許可時間")
        if operation
        else ("進場品質許可", "進場品質方向", "進場品質時間")
    )
    if (
        not q.get(permission)
        or q.get(direction) != row["方向"]
        or q.get("休市")
        or q.get("策略版本") != row["策略版本"]
        or q.get("暫停記錄新交易")
        or q.get("加碼暫停")
        or q.get("暖機等待")
        or q.get("試撮")
        or q.get("simtrade")
        or q.get("僅追蹤持倉") is not None
        or q.get("短波撤銷原因")
        or q.get("進場許可") is False
        or not previous
        or sign * (price - previous) <= 0
    ):
        return
    if row.get("短波鎖定") and q.get("短波許可計畫ID") != row.get("原始計畫ID"):
        return
    published, start = mt.stamp(q.get(at)), mt.stamp(row.get("進場時間"))
    if (
        not published
        or not start
        or not start < published <= ts
        or (ts - published).total_seconds() > 5
    ):
        return
    if row.get("到期時間"):
        expiry = mt.stamp(row["到期時間"])
        if not expiry or ts >= expiry:
            return
    if row["市場"] == "股票" and not (9, 0) <= (ts.hour, ts.minute) < (13, 15):
        return
    if mt.stock_day.sd5(row):
        shadow = dict(row)
        if mt.number(row.get("保利價")) is not None:
            mt._stock_add_observation(shadow, q, ts, price, sign, slip, previous)
        return shadow.get("獨立加碼")
    entry = row["模擬進場價"]
    recovering = (row.get("保利最大浮盈(R)") or 0) >= 0.5
    if row.get("選擇權腿"):
        floor = mt.number(row.get("保利淨額"))
        fills = mt.option_fills(row, q, True)
        if not fills or not row.get("到期時間"):
            return
        times = {code: q["權利金證據"][code]["來源時間"] for code in fills}
        if any(
            mt.stamp(t) <= start
            or q["權利金證據"][code].get("有效") is False
            or q["權利金證據"][code].get("simtrade")
            for code, t in times.items()
        ):
            return
        fill = sum(leg["買賣"] * fills[leg["代碼"]] for leg in row["選擇權腿"])
        qty = row["成本設定"]["futures_contracts"]
        # Long premium or defined-width credit spread. Charge round-trip fees and
        # current leg taxes, without inferring future premiums from the index.
        cost = mt.trade_pnl({**row, "進場權利金": fills}, fill, fills)["交易成本"]
        risk = (fill + row.get("限定風險寬度", 0)) * qty * row["乘數"]
        edge = fill - entry
        extra = {"權利金": fills, "各腿時間": times}
        if risk <= 0:
            return
        if floor is None:
            if not recovering or edge >= 0:
                return
            extra["損失界線"] = -row["初始風險"]
        elif risk + cost > row["初始風險"] + floor:
            return
    else:
        floor = mt.number(row.get("保利價"))
        fill = price + sign * slip
        edge = sign * (fill - entry)
        if mt.index_policy.short_v6(row):
            # IG6+ (IG6/IG7) 5-min short wave: disable averaging down (攤平) and require confirmed >=1.0R
            # trend profit with breakeven+ floor before scale-in (加碼).
            if edge <= 0:
                return
            if floor is None or sign * (floor - entry) < 0 or (row.get("保利最大浮盈(R)") or 0) < 1.0:
                return
        baseline = mt.trade_pnl(row, row["停損價"] - sign * slip)
        if not baseline:
            return
        if floor is None and recovering and edge < 0:
            # This stop belongs only to the paired scenario. It never moves the original stop.
            floor = entry - sign * 0.4 * row["初始風險"]
        if (
            floor is None
            or sign * (floor - row["停損價"]) <= 0
            or sign * (price - floor) <= 0
            or sign * (row["目標價"] - fill) <= 0
        ):
            return
        economics = mt.entry_economics({**row, "進場價": price, "停損價": floor}, price)
        if economics["未建立原因"]:
            return
        combined = (
            mt.trade_pnl(row, floor - sign * slip)["模擬損益"] + economics["停損淨損益"]
        )
        if round(combined, 2) < baseline["模擬損益"]:
            return
        extra = {"合計估損益": round(combined, 2)}
        if row.get("保利價") is None:
            extra["損失界線"] = baseline["模擬損益"]
    if "損失界線" in extra:
        if not row.get("選擇權腿") and sign * (price - floor) <= row["跳動點"]:
            return
        exits = mt.option_fills(row, q, False) if row.get("選擇權腿") else None
        net = paired_net(row, {**extra, "價格": fill}, price - sign * slip, exits)
        if net is None or net <= extra["損失界線"]:
            return
    if abs(edge) > 1e-8:
        return dict(
            方式="攤平" if edge < 0 else "加碼",
            價格=fill,
            時間=ts.isoformat(),
            序號=q["序號"],
            串流識別=q["串流識別"],
            防護=floor,
            **extra,
        )


def paired_net(row, item, exit_price, exits):
    from model_tracking import trade_pnl

    other = {**row, "模擬進場價": item["價格"], "進場權利金": item.get("權利金")}
    a, b = trade_pnl(row, exit_price, exits), trade_pnl(other, exit_price, exits)
    return round(a["模擬損益"] + b["模擬損益"], 2) if a and b else None


def guard_pair(row, price, exit_price, exits, ts, sign):
    item = row.get("獨立加碼") or {}
    if "損失界線" not in item or "結案時間" in item or row.get("資料缺口"):
        return
    net = paired_net(row, item, exit_price, exits)
    if net is not None and (
        net <= item["損失界線"] or (not exits and sign * (price - item["防護"]) <= 0)
    ):
        item.update(結案時間=ts.isoformat(), 出場價=exit_price, 合計淨損益=net)
        if exits:
            item["出場權利金"] = exits


def observe(row, q, ts, price, sign, slip, previous, continuous):
    from model_tracking import stamp

    prior = row.pop("加碼候選", None)
    if (
        not continuous
        or row.get("獨立加碼")
        or row.get("資料缺口")
        or row.get("暫定收盤")
        or row.get("狀態") != "模擬持倉"
        or row.get("重複持倉隔離")
    ):
        return
    item = _candidate(row, q, ts, price, sign, slip, previous)
    if not item:
        return
    item["版本"] = "A2"
    if (
        prior
        and prior["方式"] == item["方式"]
        and prior["串流識別"] == item["串流識別"]
        and prior["序號"] + 1 == item["序號"]
        and 0 < (ts - stamp(prior["時間"])).total_seconds() <= 5
        and all(
            stamp(t) > stamp(prior["時間"]) for t in item.get("各腿時間", {}).values()
        )
    ):
        item["提示時間"] = prior["時間"]
        row["獨立加碼"] = item
    else:
        row["加碼候選"] = item


def label(row, now):
    from model_tracking import stamp

    if row.get("狀態") != "模擬持倉" or row.get("資料缺口") or row.get("暫定收盤"):
        return ""
    done = row.get("獨立加碼")
    item = done or row.get("加碼候選")
    if not item or (
        not done and not 0 <= (stamp(now) - stamp(item["時間"])).total_seconds() <= 5
    ):
        return ""
    if item.get("結案時間"):
        return "已防守出場"
    price = (row["模擬進場價"] + item["價格"]) / 2 if done else item["價格"]
    unit = "權利金" if row.get("選擇權腿") else ""
    value = f"{price:,.4f}".rstrip("0").rstrip(".")
    return (
        ("已" if done else "可")
        + item["方式"]
        + " "
        + unit
        + ("均" if done else "")
        + value
    )


def show(ui, row, now):
    text = label(row, now)
    if not text:
        return ""
    seen = ui.session_state.setdefault("_simulation_add_alerts", {})
    key = str(row.get("交易ID"))
    stage = text.split()[0]
    if seen.get(key) != stage:
        seen[key] = stage
        if len(seen) > 256:
            seen.pop(next(iter(seen)))
        side = "多" if row["方向"] in ("多頭", "偏多") else "空"
        ui.toast(f"{row.get('名稱') or row['代碼']} {side}·模擬{text}")
    return text
