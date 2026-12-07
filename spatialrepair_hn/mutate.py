"""Gài lỗi có kiểm soát vào SQL chuẩn để tạo kho SQL lỗi có nhãn (S1–T2).

Mỗi hàm gen_Hx(sql, question, kg) trả về danh sách (sql_lỗi, mô tả). Chỉ giữ đột biến làm đổi kết quả
(lọc ở script make_mutants.py bằng cách chạy thật).
"""
import random, re
from sqlglot import exp
from spatialrepair_hn.rules import CODES, parse, render, fname, fargs, table_of, geom_kind, cte_names, ROAD_COUNT_Q, ASK_KM, ASK_KM2, \
    RADIUS_KM, MIN_Q, SUPER, q_concepts


def _each_node(sql, pred, edit):
    """Áp dụng edit cho từng node thoả pred (mỗi đột biến sửa đúng 1 chỗ)."""
    t = parse(sql)
    n_targets = sum(1 for n in t.walk() if pred(n, t))
    out = []
    for i in range(n_targets):
        t2 = parse(sql)
        targets = [n for n in t2.walk() if pred(n, t2)]
        if i < len(targets):
            d = edit(targets[i], t2)
            if d:
                out.append((render(t2), d))
    return out


def gen_S1(sql, q, kg):
    out = []
    for n in parse(sql).walk():
        pass
    def pred(n, t):
        return (fname(n) or "") in kg["metric_funcs"] and any(isinstance(a, exp.Cast) and a.to.this == exp.DataType.Type.GEOGRAPHY
                                                              for a in fargs(n))
    def edit(n, t):
        for a in fargs(n):
            if isinstance(a, exp.Cast) and a.to.this == exp.DataType.Type.GEOGRAPHY:
                a.replace(a.this.copy())
        return f"bỏ ::geography trong {fname(n)}"
    return _each_node(sql, pred, edit)[:2]


def gen_S2(sql, q, kg):
    def pred(n, t):
        return fname(n) == "st_intersects" and len(fargs(n)) == 2 and \
            all(isinstance(x, exp.Column) and table_of(x, t, kg) == "adm_ward" for x in fargs(n))
    def edit(n, t):
        n.replace(exp.Anonymous(this="ST_Touches", expressions=[x.copy() for x in fargs(n)]))
        return "ST_Intersects -> ST_Touches (phường giáp nhau)"
    return _each_node(sql, pred, edit)


WRONG_VALUE = {"hospital": "hospitals", "school": "School", "marketplace": "market", "bus_stop": "bus stop", "bus_station": "bus_terminal",
               "station": "train_station", "atm": "ATM", "bank": "banks", "hotel": "hotels", "restaurant": "restaurants",
               "lake": "lakes", "reservoir": "reservoirs", "pond": "ponds", "park": "parks", "forest": "forests",
               "cemetery": "graveyard", "industrial": "industry", "commercial": "commerce", "apartments": "apartment",
               "police": "police_station", "university": "universities", "Phường": "phuong", "Xã": "xa",
               "motorway": "highway_motorway", "trunk": "trunks", "primary": "primary_road", "residential": "residential_road",
               "river": "rivers", "canal": "canals", "highway": "road"}


def gen_K1(sql, q, kg):
    def pred(n, t):
        return isinstance(n, exp.Literal) and n.is_string and n.this in WRONG_VALUE and \
            isinstance(n.parent, (exp.EQ, exp.In)) and isinstance(n.parent.this, exp.Column) and \
            n.parent.this.name.lower() in ("type", "subtype", "amenity")
    def edit(n, t):
        old = n.this; n.replace(exp.Literal.string(WRONG_VALUE[old]))
        return f"'{old}' -> '{WRONG_VALUE[old]}'"
    return _each_node(sql, pred, edit)[:1]


def gen_K2(sql, q, kg):
    cs = q_concepts(q, kg)
    out = []
    if any(c["table"] == "water_body" and "lake" in c["values"] for c in cs) and "'lake', 'reservoir'" in sql:
        out.append((sql.replace("IN ('lake', 'reservoir')", "= 'lake'", 1), "'hồ' chỉ lấy lake (thiếu reservoir)"))
        out.append((sql.replace("IN ('lake', 'reservoir')", "IN ('lake', 'reservoir', 'water')", 1), "'hồ' lấy thêm water"))
    for c in cs:
        if c["table"] == "poi" and c["values"][0] in ("hospital", "school", "hotel"):
            m = re.search(r"\bFROM poi (AS )?(\w+)|\bJOIN poi (AS )?(\w+)", sql)
            if m:
                out.append((re.sub(r"\b(FROM|JOIN) poi\b", r"\1 building", sql, count=1), f"{c['values'][0]}: poi -> building"))
                break
    return out[:2]


def _swap(t, s, s2):
    if s is t:
        return render(s2)
    t2 = t.copy()
    tgt = [x for x in t2.find_all(exp.Select) if x.sql() == s.sql()][0]
    tgt.replace(s2)
    return render(t2)


def gen_Q1(sql, q, kg):
    """Đổi cách lấy 'nhất' giữ đồng hạng (WHERE x = (SELECT MAX(x) ...) hoặc RANK() <= k) thành ORDER BY ... LIMIT k."""
    if not SUPER.search(q or ""):
        return []
    out = []
    t = parse(sql)
    for s in t.find_all(exp.Select):
        w = s.args.get("where")
        if not w or not isinstance(w.this, (exp.EQ, exp.LTE)):
            continue
        cond = w.this
        if isinstance(cond, exp.EQ) and isinstance(cond.expression, exp.Subquery):
            agg = cond.expression.this.expressions[0] if cond.expression.this.expressions else None
            if isinstance(agg, (exp.Max, exp.Min)) and isinstance(cond.this, exp.Column):
                s2 = s.copy()
                s2.set("where", None)
                s2.set("order", exp.Order(expressions=[exp.Ordered(this=cond.this.copy(), desc=isinstance(agg, exp.Max))]))
                s2.set("limit", exp.Limit(expression=exp.Literal.number(1)))
                out.append((_swap(t, s, s2), "MAX/MIN -> ORDER BY ... LIMIT 1"))
        elif isinstance(cond, exp.LTE) and isinstance(cond.this, exp.Column) and cond.this.name.lower() == "rk":
            # tìm CTE chứa RANK() OVER (ORDER BY key) AS rk, lấy nguồn của CTE đó
            src = s.args.get("from") or s.args.get("from_")
            cte_name = src.this.name if src is not None else None
            cte = next((c for c in t.find_all(exp.CTE) if c.alias_or_name == cte_name), None)
            win = cte.this.find(exp.Window) if cte is not None else None
            if win is None:
                continue
            base_src = cte.this.args.get("from") or cte.this.args.get("from_")
            s2 = s.copy()
            s2.set("where", None)
            s2.set("from_" if "from_" in s2.args else "from", base_src.copy())
            s2.set("order", win.args["order"].copy())
            s2.set("limit", exp.Limit(expression=cond.expression.copy()))
            out.append((_swap(t, s, s2), "RANK() <= k -> ORDER BY ... LIMIT k"))
    return out[:1]


def gen_K3(sql, q, kg):
    out = []
    for m in re.finditer(r"(\w+\.)?name = '((?:[^']|'')+)'", sql):
        nm = m.group(2).replace("''", "'")
        low = nm.lower()
        for tb, names in kg["_names_lower"].items():
            if low in names and sum(1 for x in names if low in x) > 1:
                pat = "%" + nm.replace("'", "''") + "%"
                out.append((sql[:m.start()] + f"{m.group(1) or ''}name ILIKE '{pat}'" + sql[m.end():], f"name = '{nm}' -> ILIKE '%{nm}%'"))
                break
        if out:
            break
    return out


def gen_R1(sql, q, kg):
    return [(sql.replace("directed := TRUE", "directed := FALSE"), "directed := false")] if "directed := TRUE" in sql else []


def gen_R2(sql, q, kg):
    m = re.search(r"PGR_DIJKSTRA\('((?:[^']|'')*)'", sql, re.I)
    if not m:
        return []
    return [(sql[:m.start(1)] + "SELECT id, source, target, cost, reverse_cost FROM traffic" + sql[m.end(1):],
             "đồ thị gồm cả đường sắt/lối đi bộ")]


def gen_K4(sql, q, kg):
    if ROAD_COUNT_Q.search(q or "") and "COUNT(DISTINCT name)" in sql and "FROM traffic" in sql:
        return [(sql.replace("COUNT(DISTINCT name)", "COUNT(*)", 1), "COUNT(DISTINCT name) -> COUNT(*)")]
    return []


def gen_Q2(sql, q, kg):
    out = []
    if ASK_KM2.search(q or "") and "/ 1e6" in sql.replace("/ 1000000", "/ 1e6"):
        out.append((re.sub(r" / (1e6|1000000)", "", sql, count=1), "bỏ / 1e6 (trả m² thay vì km²)"))
    elif ASK_KM.search(q or "") and " / 1000" in sql:
        out.append((sql.replace(" / 1000", "", 1), "bỏ / 1000 (trả mét thay vì km)"))
    m = RADIUS_KM.search(q or "")
    if m:
        r = float(m.group(2).replace(",", "."))
        mm = re.search(rf", {int(r * 1000)}\)", sql)
        if mm:
            out.append((sql[:mm.start()] + f", {int(r)})" + sql[mm.end():], f"bán kính {int(r)} km viết thành {int(r)}"))
    return out[:1]


SCHEMA_MUT = [("adm_tinh", "adm_hanoi"), ("water_body", "water_bodies"), ("landuse_area", "landuse"), ("poi", "pois"),
              ("adm_ward", "adm_wards")]


def gen_G(sql, q, kg):
    out = []
    for good, bad in SCHEMA_MUT:
        if re.search(rf"\b(FROM|JOIN) {good}\b", sql):
            out.append((re.sub(rf"\b(FROM|JOIN) {good}\b", rf"\1 {bad}", sql, count=1), f"bảng {good} -> {bad}"))
            break
    m = re.search(r"\b(\w+)\.geom\b", sql)
    if m and m.group(1) not in ("a", "b", "r", "e", "s") and not out:
        out.append((sql[:m.start()] + f"{m.group(1)}.geometry" + sql[m.end():], "cột geom -> geometry"))
    return out[:1]


def gen_S3(sql, q, kg):
    def pred(n, t):
        return fname(n) == "st_within" and len(fargs(n)) == 2 and geom_kind(fargs(n)[0], t, kg) in ("POINT", "LINE") \
            and geom_kind(fargs(n)[1], t, kg) == "POLYGON"
    def edit(n, t):
        a, b = [x.copy() for x in fargs(n)]
        n.replace(exp.Anonymous(this="ST_Within", expressions=[b, a]))
        return "đảo đối số ST_Within"
    return _each_node(sql, pred, edit)[:1]


def gen_Q3(sql, q, kg):
    if MIN_Q.search(q or "") and "FROM adm_ward AS w LEFT JOIN" in sql:
        return [(sql.replace("LEFT JOIN", "JOIN", 1), "LEFT JOIN -> JOIN")]
    return []


PREFIXES = ("Phường ", "Xã ", "Đường ", "Phố ", "Hồ ", "Sông ", "Chợ ")


def gen_K5(sql, q, kg):
    for m in re.finditer(r"name = '((?:[^']|'')+)'", sql):
        nm = m.group(1).replace("''", "'")
        for p in PREFIXES:
            if nm.startswith(p):
                short = nm[len(p):]
                if not any(short.lower() in d for d in kg["_names_lower"].values()):
                    return [(sql[:m.start(1)] + short.replace("'", "''") + sql[m.end(1):], f"'{nm}' -> '{short}' (bỏ tiền tố)")]
    return []


def gen_T1(sql, q, kg):
    t = parse(sql)
    sel = t if isinstance(t, exp.Select) else t.find(exp.Select)
    for e in sel.expressions:
        inner = e.this if isinstance(e, exp.Alias) else e
        if inner.find(exp.Anonymous, exp.Div) is not None and inner.find(exp.Window) is None:
            r = exp.Round(this=inner.copy(), decimals=exp.Literal.number(2))
            inner.replace(r)
            return [(render(t), "bọc ROUND(x, 2) không ép numeric")]
    return []



def gen_T2(sql, q, kg):
    """Bỏ một cột khỏi GROUP BY trong khi cột đó vẫn được SELECT ngoài hàm gộp -> PostgreSQL báo lỗi khi chạy."""
    def pred(n, t):
        if not isinstance(n, exp.Select) or n.args.get("group") is None:
            return False
        plain = {c.sql() for e in n.expressions for c in e.find_all(exp.Column) if c.find_ancestor(exp.AggFunc) is None
                 and c.find_ancestor(exp.Select) is n}
        return any(isinstance(g, exp.Column) and g.sql() in plain for g in n.args["group"].expressions)
    def edit(n, t):
        plain = {c.sql() for e in n.expressions for c in e.find_all(exp.Column) if c.find_ancestor(exp.AggFunc) is None
                 and c.find_ancestor(exp.Select) is n}
        grp = n.args["group"]
        for g in list(grp.expressions):
            if isinstance(g, exp.Column) and g.sql() in plain:
                if len(grp.expressions) == 1:
                    n.set("group", None)
                else:
                    g.pop()
                return f"bỏ {g.sql()} khỏi GROUP BY"
        return None
    return _each_node(sql, pred, edit)[:1]


MUT_CODES = CODES + ["T2"]          # T2 không nằm trong CODES vì chỉ phát hiện khi chạy
GENERATORS = {c: globals()[f"gen_{c}"] for c in MUT_CODES}
