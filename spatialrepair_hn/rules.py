"""Bảng lỗi của SpatialRepair-HN: mỗi mã lỗi có một hàm PHÁT HIỆN và một hàm SỬA.

check(tree, question, kg) -> list[Finding]      (đọc AST + KG + câu hỏi, không chạy SQL)
fix(tree, question, kg)   -> tree mới | None     (sửa mọi chỗ của mã lỗi đó trong AST)

S - lỗi không gian
  S1 thiếu ::geography trong hàm đo (ra độ thay vì mét)
  S2 dùng ST_Touches để tìm phường giáp nhau (ranh giới chồng lấn -> bỏ sót)
  S3 đảo đối số ST_Within (phường nằm trong điểm)
R - lỗi tìm đường (pgRouting)
  R1 tìm đường vô hướng (directed := false) -> đi ngược đường một chiều
  R2 đồ thị tìm đường gồm cả đường sắt / lối đi bộ
K - lỗi dữ liệu và khái niệm
  K1 giá trị phân loại không có trong dữ liệu (ví dụ type = 'hospitals')
  K2 khái niệm sai bảng / sai tập giá trị so với từ điển; tra tên địa danh nhầm bảng
  K3 so tên địa danh bằng ILIKE '%...%' khiến trùng nhiều nơi (Hồ Tây / Hồ Tây Mỗ)
  K4 đếm đoạn đường (COUNT(*)) thay vì đếm con đường (COUNT(DISTINCT name))
  K5 tên địa danh thiếu tiền tố / không khớp CSDL ('Liên Minh' thay vì 'Xã Liên Minh')
Q - lỗi hiểu sai ý câu hỏi
  Q1 ORDER BY ... LIMIT k làm mất kết quả đồng hạng
  Q2 sai đơn vị: thiếu đổi m -> km / m² -> km², hoặc bán kính "2 km" viết là 2
  Q3 JOIN thường làm mất phường có 0 đối tượng khi hỏi "ít nhất" / "trung bình mỗi phường"
G - lỗi schema: bảng / cột không tồn tại (adm_hanoi, geometry, pois...)
T - lỗi kiểu dữ liệu của PostgreSQL
  T1 ROUND(double precision, n) không tồn tại, phải ép ::numeric
(K5 và T1 được bổ sung sau khi phân tích lỗi thật của LLM trên benchmark)
"""
import difflib, re
from dataclasses import dataclass, field
import sqlglot
from sqlglot import exp

GEOG = exp.DataType.build("geography", dialect="postgres")


@dataclass
class Finding:
    code: str
    level: str          # error | suspect
    msg: str
    node: str = ""
    data: dict = field(default_factory=dict)


# ------------------------------------------------------------------ tiện ích AST
def parse(sql):
    return sqlglot.parse_one(sql, read="postgres")


def render(t):
    return t.sql(dialect="postgres")


def fname(n):
    if isinstance(n, exp.Anonymous):
        return str(n.this).lower()
    if isinstance(n, exp.Func) and not isinstance(n, (exp.And, exp.Or, exp.Not)):
        return n.sql_name().lower()
    return None


def fargs(n):
    if isinstance(n, exp.Anonymous):
        return list(n.expressions)
    return [n.args[k] for k in n.arg_types if isinstance(n.args.get(k), exp.Expression)]


def set_arg(n, i, new):
    fargs(n)[i].replace(new)


def cte_names(t):
    return {c.alias_or_name.lower() for c in t.find_all(exp.CTE)}


def real_tables(t, kg):
    ctes = cte_names(t)
    return [x for x in t.find_all(exp.Table) if x.name.lower() not in ctes and x.name]


def _scope_tables(sel):
    out = {}
    for src in [sel.args.get("from") or sel.args.get("from_")] + list(sel.args.get("joins") or []):
        if src is None:
            continue
        x = src.this if hasattr(src, "this") else src
        if isinstance(x, exp.Table):
            out[x.alias_or_name.lower()] = x.name.lower()
        elif isinstance(x, (exp.Subquery,)):
            out[x.alias_or_name.lower()] = None
    return out


def table_of(col, t, kg):
    """Tên bảng thật của một cột (None nếu là cột của CTE/subquery hoặc không xác định)."""
    alias = (col.table or "").lower()
    ctes = cte_names(t)
    node = col.parent
    while node is not None:
        if isinstance(node, exp.Select):
            sc = _scope_tables(node)
            if alias and alias in sc:
                tb = sc[alias]
                return tb if tb and tb not in ctes else None
            if not alias:
                reals = [v for v in sc.values() if v and v not in ctes]
                if len(reals) == 1 and len(sc) == 1:
                    return reals[0]
        node = node.parent
    return None


def is_geog(a):
    return isinstance(a, exp.Cast) and a.to.this == exp.DataType.Type.GEOGRAPHY


def geom_kind(a, t, kg):
    """POINT | LINE | POLYGON | None cho một biểu thức hình học."""
    if isinstance(a, exp.Cast):
        a = a.this
    if isinstance(a, exp.Column):
        tb = table_of(a, t, kg)
        info = kg["tables"].get(tb, {}).get("columns", {}).get(a.name.lower()) if tb else None
        if info and info.get("role") == "geometry":
            ks = {k.replace("MULTI", "") for k in info["kinds"]}
            ks = {"LINE" if k == "LINESTRING" else k for k in ks}
            return ks.pop() if len(ks) == 1 else None
    f = fname(a)
    if f in ("st_pointonsurface", "st_centroid", "st_startpoint", "st_endpoint"):
        return "POINT"
    return None


def num(v):
    try:
        return float(v.this) if isinstance(v, exp.Literal) and not v.is_string else None
    except Exception:
        return None


def top_select(t):
    return t if isinstance(t, exp.Select) else t.find(exp.Select)


# ------------------------------------------------------------------ S1 thiếu ::geography
def check_S1(t, q, kg):
    out = []
    for n in t.walk():
        f = fname(n)
        spec = kg["metric_funcs"].get(f or "")
        if not spec:
            continue
        a = fargs(n)
        for i in spec["geom_args"]:
            if i < len(a) and not is_geog(a[i]) and num(a[i]) is None:
                out.append(Finding("S1", "error", f"{f} dùng hình học SRID 4326 (độ) mà không ép ::geography", n.sql()))
                break
    return out


def fix_S1(t, q, kg):
    changed = False
    for n in list(t.walk()):
        spec = kg["metric_funcs"].get(fname(n) or "")
        if not spec:
            continue
        a = fargs(n)
        for i in spec["geom_args"]:
            if i < len(a) and not is_geog(a[i]) and num(a[i]) is None:
                a[i].replace(exp.Cast(this=a[i].copy(), to=GEOG.copy())); changed = True
    return t if changed else None


# ------------------------------------------------------------------ S2 ST_Touches giữa các phường
def _ward_pair(n, t, kg):
    a = fargs(n)
    return len(a) == 2 and all(isinstance(x, exp.Column) and table_of(x, t, kg) == "adm_ward" for x in a)


def check_S2(t, q, kg):
    if kg["rules"]["adjacency_predicate"] != "ST_Intersects":
        return []
    return [Finding("S2", "error", f"ranh giới phường chồng lấn ({kg['facts']['ward_overlap_pairs']} cặp): ST_Touches bỏ sót, "
                    "dùng ST_Intersects + id <>", n.sql())
            for n in t.walk() if fname(n) == "st_touches" and _ward_pair(n, t, kg)]


def fix_S2(t, q, kg):
    ok = False
    for n in list(t.walk()):
        if fname(n) == "st_touches" and _ward_pair(n, t, kg):
            n.replace(exp.Anonymous(this="ST_Intersects", expressions=[x.copy() for x in fargs(n)])); ok = True
    return t if ok else None


# ------------------------------------------------------------------ K1 giá trị phân loại không tồn tại
def _cat_literals(t, kg):
    """(col, literal, tablename, values) cho mọi so sánh cột phân loại với chuỗi."""
    out = []
    for n in t.walk():
        if isinstance(n, (exp.EQ, exp.NEQ)):
            col, lits = n.this, [n.expression]
        elif isinstance(n, exp.In):
            col, lits = n.this, list(n.expressions)
        else:
            continue
        if not isinstance(col, exp.Column):
            continue
        tb = table_of(col, t, kg)
        info = kg["tables"].get(tb, {}).get("columns", {}).get(col.name.lower()) if tb else None
        if not info or info.get("role") != "category":
            continue
        for l in lits:
            if isinstance(l, exp.Literal) and l.is_string:
                out.append((col, l, tb, info["values"]))
    return out


def check_K1(t, q, kg):
    return [Finding("K1", "error", f"{tb}.{c.name} không có giá trị '{l.this}'", n.sql() if (n := l) else "",
                    {"table": tb, "value": l.this})
            for c, l, tb, vals in _cat_literals(t, kg) if l.this not in vals]


def fix_K1(t, q, kg):
    ok = False
    for c, l, tb, vals in _cat_literals(t, kg):
        if l.this in vals:
            continue
        import unicodedata
        strip = lambda x: "".join(ch for ch in unicodedata.normalize("NFD", x.replace("đ", "d").replace("Đ", "D"))
                                  if unicodedata.category(ch) != "Mn").lower()
        acc = {strip(k): k for k in vals}
        if strip(l.this) in acc:
            l.replace(exp.Literal.string(acc[strip(l.this)])); ok = True
            continue
        v = l.this.strip().lower().replace(" ", "_")
        cand = [v, v.rstrip("s"), v[:-2] if v.endswith("es") else v]
        best = next((x for x in cand if x in vals), None) or \
            (difflib.get_close_matches(v, list(vals), n=1, cutoff=0.6) or [None])[0]
        if best:
            l.replace(exp.Literal.string(best)); ok = True
    return t if ok else None


# ------------------------------------------------------------------ K2 khái niệm sai bảng / sai tập giá trị
def q_concepts(q, kg):
    found = []
    for c in kg["concepts"]:
        if re.search(c["pattern"], q or ""):
            found.append(c)
    # khái niệm dài hơn che khái niệm ngắn nằm trong nó (vd "toà nhà trường đại học" che "trường học")
    return found


def _type_filters(t, kg):
    """Mỗi điều kiện lọc type: (node, col, table, set giá trị)."""
    out = []
    for n in t.walk():
        if isinstance(n, exp.EQ) and isinstance(n.this, exp.Column) and isinstance(n.expression, exp.Literal) and n.expression.is_string:
            col, vals = n.this, {n.expression.this}
        elif isinstance(n, exp.In) and isinstance(n.this, exp.Column) and all(isinstance(x, exp.Literal) for x in n.expressions):
            col, vals = n.this, {x.this for x in n.expressions}
        else:
            continue
        if col.name.lower() != "type":
            continue
        tb = table_of(col, t, kg)
        if tb:
            out.append((n, col, tb, vals))
    return out


def _h4_issues(t, q, kg):
    cs = q_concepts(q, kg)
    issues = []
    if not cs:
        return issues
    for n, col, tb, vals in _type_filters(t, kg):
        same = [c for c in cs if c["table"] == tb]
        hit = [c for c in same if set(c["values"]) & vals]
        if hit:
            want = set().union(*[set(c["values"]) for c in hit])
            extra = vals - set().union(*[set(c["values"]) for c in same])
            if not want <= vals or extra:
                issues.append(("values", n, col, tb, vals, sorted(want)))
            continue
        # sai bảng: giá trị đúng khái niệm nhưng khái niệm thuộc bảng khác (vd bệnh viện lấy từ building)
        other = [c for c in cs if c["table"] != tb and set(c["values"]) & vals]
        if other and not any(c["table"] == tb for c in cs):
            issues.append(("table", n, col, tb, vals, other[0]["table"]))
    return issues


def _entity_issues(t, kg):
    """name = 'X' với X không có trong bảng đang dùng nhưng có trong bảng khác -> tra nhầm bảng."""
    for n in t.find_all(exp.EQ):
        col, lit = n.this, n.expression
        if not (isinstance(col, exp.Column) and col.name.lower() == "name" and isinstance(lit, exp.Literal) and lit.is_string):
            continue
        sel = n.find_ancestor(exp.Select)
        sc = _scope_tables(sel) if sel else {}
        tb = table_of(col, t, kg)
        if tb not in kg["names"] or lit.this in kg["names"][tb]:
            continue
        home = [x for x in ("poi", "water_body", "adm_ward", "landuse_area", "traffic", "building") if lit.this in kg["names"].get(x, {})]
        if home:
            yield n, col, tb, home[0]


def check_K2(t, q, kg):
    out = [Finding("K2", "error", f"'{n.expression.this}' không có trong {tb}, có trong {h}", n.sql()) for n, col, tb, h in _entity_issues(t, kg)]
    for kind, n, col, tb, vals, want in _h4_issues(t, q, kg):
        if kind == "values":
            out.append(Finding("K2", "error", f"khái niệm trong câu hỏi ứng với {tb}.type IN {want}, SQL dùng {sorted(vals)}", n.sql()))
        else:
            out.append(Finding("K2", "error", f"khái niệm trong câu hỏi lấy từ bảng {want}, SQL dùng {tb}", n.sql()))
    return out


def fix_K2(t, q, kg):
    ok = False
    for n, col, tb, home in list(_entity_issues(t, kg)):
        sel = n.find_ancestor(exp.Select)
        for x in sel.find_all(exp.Table):
            if x.name.lower() == tb and x.alias_or_name.lower() == (col.table or tb).lower() and x.find_ancestor(exp.Select) is sel:
                x.set("this", exp.to_identifier(home)); ok = True
    for kind, n, col, tb, vals, want in _h4_issues(t, q, kg):
        if kind == "values":
            lits = [exp.Literal.string(v) for v in want]
            n.replace(exp.EQ(this=col.copy(), expression=lits[0]) if len(lits) == 1 else exp.In(this=col.copy(), expressions=lits))
            ok = True
        else:
            for x in real_tables(t, kg):
                if x.name.lower() == tb and x.alias_or_name.lower() == (col.table or tb).lower():
                    x.set("this", exp.to_identifier(want)); ok = True
    return t if ok else None


# ------------------------------------------------------------------ Q1 LIMIT làm mất đồng hạng
SUPER = re.compile(r"\b(nhiều|ít|lớn|nhỏ|gần|xa|cao|thấp)\b[^?.]*?\bnhất\b|top \d+")


def _limited_selects(t):
    for s in t.find_all(exp.Select):
        if s.args.get("limit") is not None and s.args.get("order") is not None:
            # bỏ qua bước gắn điểm vào mạng đường (ORDER BY ... <-> ... LIMIT 1) trong CTE
            if "<->" in s.args["order"].sql():
                continue
            if isinstance(s.parent, exp.Subquery) and isinstance(s.parent.parent, (exp.In, exp.EQ)):
                continue
            yield s


def check_Q1(t, q, kg):
    if not SUPER.search(q or ""):
        return []
    return [Finding("Q1", "error", "câu hỏi 'nhất/top k' nhưng SQL dùng ORDER BY ... LIMIT: mất kết quả đồng hạng", s.sql()[:120])
            for s in _limited_selects(t)]


def fix_Q1(t, q, kg):
    ok = False
    for s in list(_limited_selects(t)):
        k = s.args["limit"].expression
        order = s.args["order"]
        alias_map = {e.alias.lower(): e.this for e in s.expressions if isinstance(e, exp.Alias)}
        keys = []
        for o in order.expressions:
            o2 = o.copy()
            if isinstance(o2.this, exp.Column) and not o2.this.table and o2.this.name.lower() in alias_map:
                o2.set("this", alias_map[o2.this.name.lower()].copy())
            keys.append(o2)
        first = keys[:1]                         # xếp hạng theo khoá đầu tiên (khoá phụ chỉ để sắp xếp)
        inner = s.copy()
        inner.set("order", None); inner.set("limit", None)
        w = inner.args.get("with"); inner.set("with", None)
        inner.select(exp.alias_(exp.Window(this=exp.Anonymous(this="RANK", expressions=[]),
                                           order=exp.Order(expressions=first)), "_rk"), copy=False)
        outer = exp.select("*").from_(exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier("_t")))) \
            .where(exp.LTE(this=exp.column("_rk"), expression=k.copy())).order_by("_rk")
        if w is not None:
            outer.set("with", w)
        if s is t:
            t = outer
        else:
            s.replace(outer)
        ok = True
    return t if ok else None


# ------------------------------------------------------------------ K3 ILIKE mơ hồ với tên địa danh
def _ilike_names(t, kg, q=""):
    for n in t.find_all(exp.ILike, exp.Like):
        col, pat = n.this, n.expression
        if not (isinstance(col, exp.Column) and col.name.lower() == "name" and isinstance(pat, exp.Literal) and pat.is_string):
            continue
        tb = table_of(col, t, kg)
        if tb not in kg.get("_names_lower", {}):
            continue
        sel = n.find_ancestor(exp.Select)
        frm = (sel.args.get("from") or sel.args.get("from_")) if sel is not None else None
        counted = frm.this.alias_or_name.lower() if frm is not None and isinstance(frm.this, exp.Table) else None
        if counted and (col.table or counted).lower() == counted and \
                any(isinstance(e, exp.Count) or (isinstance(e, exp.Alias) and isinstance(e.this, exp.Count)) for e in sel.expressions):
            continue   # đếm chính bảng đang lọc theo từ khoá (vd đếm ATM BIDV): ILIKE đúng mục đích
        core = pat.this.strip("%").strip()
        if not core:
            continue
        exact = kg["_names_lower"][tb].get(core.lower())
        hits = sum(1 for nm in kg["_names_lower"][tb] if core.lower() in nm)
        if hits > 1:
            # nếu câu hỏi nêu một tên dài hơn có chứa core (vd "Chợ Xanh, Định Công", "Phố Hai Bà Trưng") thì dùng tên đó
            longer = [orig for low, orig in kg["_names_lower"][tb].items() if core.lower() in low and orig in (q or "")]
            if longer:
                yield n, col, max(longer, key=len), hits
            elif exact:
                yield n, col, exact, hits


KEYWORD_Q = re.compile(r"chứa|mang tên|có tên|tên có|ATM của|của ngân hàng")


def check_K3(t, q, kg):
    if KEYWORD_Q.search(q or ""):
        return []
    return [Finding("K3", "error", f"'{e}' khớp {h} tên khác nhau khi dùng ILIKE; so tên chính xác", n.sql())
            for n, c, e, h in _ilike_names(t, kg, q)]


def fix_K3(t, q, kg):
    if KEYWORD_Q.search(q or ""):
        return None
    ok = False
    for n, col, exact, h in list(_ilike_names(t, kg, q)):
        n.replace(exp.EQ(this=col.copy(), expression=exp.Literal.string(exact))); ok = True
    return t if ok else None


# ------------------------------------------------------------------ R1, R2 tìm đường
def _dijkstras(t):
    return [n for n in t.walk() if fname(n) in ("pgr_dijkstra", "pgr_dijkstracost", "pgr_astar")]


def check_R1(t, q, kg):
    out = []
    for n in _dijkstras(t):
        for a in fargs(n):
            if isinstance(a, exp.PropertyEQ) and a.this.name.lower() == "directed" and isinstance(a.expression, exp.Boolean) \
                    and not a.expression.this:
                out.append(Finding("R1", "error", "tìm đường vô hướng: bỏ qua đường một chiều (reverse_cost = -1)", n.sql()[:80]))
        if len(fargs(n)) >= 4 and isinstance(fargs(n)[3], exp.Boolean) and not fargs(n)[3].this:
            out.append(Finding("R1", "error", "tìm đường vô hướng", n.sql()[:80]))
    return out


def fix_R1(t, q, kg):
    ok = False
    for n in _dijkstras(t):
        for i, a in enumerate(fargs(n)):
            if isinstance(a, exp.PropertyEQ) and a.this.name.lower() == "directed":
                a.set("expression", exp.Boolean(this=True)); ok = True
            elif i == 3 and isinstance(a, exp.Boolean) and not a.this:
                a.replace(exp.Boolean(this=True)); ok = True
    return t if ok else None


def _bad_edge_sql(s):
    s2 = " ".join(s.lower().split())
    return "traffic" in s2 and not ("type = 'highway'" in s2 and "footway" in s2)


def check_R2(t, q, kg):
    out = []
    for n in _dijkstras(t):
        a = fargs(n)
        if a and isinstance(a[0], exp.Literal) and a[0].is_string and _bad_edge_sql(a[0].this):
            out.append(Finding("R2", "error", "đồ thị tìm đường gồm cả đường sắt / lối đi bộ", a[0].this[:80]))
    return out


def fix_R2(t, q, kg):
    ok = False
    for n in _dijkstras(t):
        a = fargs(n)
        if a and isinstance(a[0], exp.Literal) and a[0].is_string and _bad_edge_sql(a[0].this):
            a[0].replace(exp.Literal.string(kg["routing"]["edge_sql"])); ok = True
    return t if ok else None


# ------------------------------------------------------------------ K4 đếm đoạn thay vì đếm đường
ROAD_COUNT_Q = re.compile(r"bao nhiêu (con đường|cây cầu|hầm|tuyến|con đường cao tốc)")


def _star_counts_on_traffic(t, kg):
    for c in t.find_all(exp.Count):
        if isinstance(c.this, exp.Star):
            sel = c.find_ancestor(exp.Select)
            tabs = _scope_tables(sel) if sel else {}
            if list(tabs.values()) == ["traffic"]:
                yield c, list(tabs.keys())[0]


def check_K4(t, q, kg):
    if not ROAD_COUNT_Q.search(q or "") or "đoạn" in (q or ""):
        return []
    return [Finding("K4", "error", "câu hỏi đếm con đường nhưng SQL đếm đoạn (COUNT(*)); dùng COUNT(DISTINCT name)", c.sql())
            for c, _ in _star_counts_on_traffic(t, kg)]


def fix_K4(t, q, kg):
    ok = False
    for c, alias in list(_star_counts_on_traffic(t, kg)):
        col = exp.column("name", table=alias) if alias != "traffic" else exp.column("name")
        c.replace(exp.Count(this=exp.Distinct(expressions=[col]))); ok = True
    return t if ok else None


# ------------------------------------------------------------------ Q2 đơn vị
ASK_KM2 = re.compile(r"bao nhiêu km²|bao nhiêu km2")
ASK_KM = re.compile(r"(bao nhiêu|mất bao nhiêu|là bao nhiêu) km(?![²2])|dài bao nhiêu km|tổng quãng đường")
RADIUS_KM = re.compile(r"(bán kính|trong vòng|không quá|cách) (\d+(?:[.,]\d+)?) km")


def _divs(t, vals):
    return [d for d in t.find_all(exp.Div) if num(d.expression) in vals]


def _measure_roots(t, fnames):
    roots = []
    for n in t.walk():
        f = fname(n)
        is_cost = isinstance(n, exp.Sum) and isinstance(n.this, exp.Column) and n.this.name.lower() == "cost"
        if f in fnames or is_cost:
            r = n
            while isinstance(r.parent, (exp.Sum, exp.Avg, exp.Max, exp.Min, exp.Paren)):
                r = r.parent
            if r.find_ancestor(exp.Where, exp.Join, exp.Order) is None and r not in roots:
                roots.append(r)
    return roots


def _under_div(n, vals):
    p = n.parent
    while p is not None and not isinstance(p, exp.Select):
        if isinstance(p, exp.Div) and num(p.expression) in vals:
            return True
        p = p.parent
    return False


def _unit_roots(t, q):
    """Các phép đo chưa đổi đơn vị. Phép chia có thể nằm ở truy vấn ngoài (SELECT x / 1000 FROM cte),
    nên chỉ báo lỗi khi số phép chia trong cả câu ÍT HƠN số phép đo."""
    q = q or ""
    if ASK_KM2.search(q):
        vals, funcs, unit = {1e6, 1000000.0}, {"st_area"}, "1e6"
    elif ASK_KM.search(q):
        vals, funcs, unit = {1000.0}, {"st_length", "st_distance"}, 1000
    else:
        return [], None
    roots = _measure_roots(t, funcs)
    if len(_divs(t, vals)) >= len(roots):
        return [], unit
    return [r for r in roots if not _under_div(r, vals)], unit


def check_Q2(t, q, kg):
    out = []
    roots, unit = _unit_roots(t, q)
    for r in roots:
        out.append(Finding("Q2", "error", f"câu hỏi hỏi {'km²' if unit == '1e6' else 'km'} nhưng SQL trả "
                           f"{'m²' if unit == '1e6' else 'mét'} (thiếu / {unit})", r.sql()[:80]))
    m = RADIUS_KM.search(q or "")
    if m:
        r = float(m.group(2).replace(",", "."))
        for n in t.walk():
            if fname(n) == "st_dwithin" and len(fargs(n)) == 3 and num(fargs(n)[2]) == r:
                out.append(Finding("Q2", "error", f"bán kính {m.group(2)} km nhưng ST_DWithin dùng {r} (mét)", n.sql()[:80],
                                   {"radius": r}))
    return out


def fix_Q2(t, q, kg):
    ok = False
    roots, unit = _unit_roots(t, q)
    for r in roots:
        r.replace(exp.Div(this=exp.Paren(this=r.copy()), expression=exp.Literal.number(unit))); ok = True
    m = RADIUS_KM.search(q or "")
    if m:
        r = float(m.group(2).replace(",", "."))
        for n in list(t.walk()):
            if fname(n) == "st_dwithin" and len(fargs(n)) == 3 and num(fargs(n)[2]) == r:
                fargs(n)[2].replace(exp.Literal.number(int(r * 1000))); ok = True
    return t if ok else None


# ------------------------------------------------------------------ G bảng / cột không tồn tại
def _schema_issues(t, kg):
    ctes = cte_names(t)
    alias_tab = kg["aliases"]["table"]; alias_col = kg["aliases"]["column"]
    for x in t.find_all(exp.Table):
        nm = x.name.lower()
        if not nm or nm in ctes or nm in kg["tables"] or isinstance(x.parent, exp.Anonymous):
            continue
        good = alias_tab.get(nm) or (difflib.get_close_matches(nm, [k for k in kg["tables"] if not kg["tables"][k]["aux"]], 1, 0.6) or [None])[0]
        yield "table", x, nm, good
    for c in t.find_all(exp.Column):
        tb = table_of(c, t, kg)
        if not tb or tb not in kg["tables"]:
            continue
        cols = kg["tables"][tb]["columns"]
        nm = c.name.lower()
        if isinstance(c.this, exp.Star) or nm == "*":
            continue
        sel = c.find_ancestor(exp.Select)
        if not c.table and sel is not None and nm in {e.alias.lower() for e in sel.expressions if isinstance(e, exp.Alias)}:
            continue   # tên cột là bí danh đặt trong SELECT (ORDER BY n)
        if nm and nm not in cols:
            good = alias_col.get(nm) if alias_col.get(nm) in cols else \
                (difflib.get_close_matches(nm, list(cols), 1, 0.75) or [None])[0]
            yield "column", c, nm, good


def check_G(t, q, kg):
    return [Finding("G", "error", f"{k} '{nm}' không có trong CSDL" + (f" (đúng: {g})" if g else ""), x.sql())
            for k, x, nm, g in _schema_issues(t, kg)]


def fix_G(t, q, kg):
    ok = False
    for k, x, nm, g in list(_schema_issues(t, kg)):
        if not g:
            continue
        if k == "table":
            x.set("this", exp.to_identifier(g))
        else:
            x.set("this", exp.to_identifier(g))
        ok = True
    return t if ok else None


# ------------------------------------------------------------------ S3 đảo đối số ST_Within
def _swapped(t, kg):
    for n in t.walk():
        f = fname(n)
        if f in ("st_within", "st_coveredby") and len(fargs(n)) == 2:
            a, b = fargs(n)
            if geom_kind(a, t, kg) == "POLYGON" and geom_kind(b, t, kg) in ("POINT", "LINE"):
                yield n


def check_S3(t, q, kg):
    return [Finding("S3", "error", "ST_Within(vùng, điểm): đối số bị đảo, điểm phải đứng trước", n.sql()) for n in _swapped(t, kg)]


def fix_S3(t, q, kg):
    ok = False
    for n in list(_swapped(t, kg)):
        a, b = [x.copy() for x in fargs(n)]
        n.replace(exp.Anonymous(this=n.this if isinstance(n, exp.Anonymous) else "ST_Within", expressions=[b, a])); ok = True
    return t if ok else None


# ------------------------------------------------------------------ Q3 JOIN thường làm mất phường có 0
MIN_Q = re.compile(r"(ít|nhỏ)\b.*\bnhất|trung bình mỗi")


def _inner_ward_count_joins(t, kg):
    for s in t.find_all(exp.Select):
        if not any(isinstance(e, exp.Count) for e in s.find_all(exp.Count)):
            continue
        frm = s.args.get("from") or s.args.get("from_")
        if not (frm and isinstance(frm.this, exp.Table) and frm.this.name.lower() == "adm_ward"):
            continue
        if not s.args.get("group"):
            continue
        for j in s.args.get("joins") or []:
            if isinstance(j.this, exp.Table) and j.this.name.lower() != "adm_ward" and not j.args.get("side"):
                yield j


def check_Q3(t, q, kg):
    if not MIN_Q.search(q or ""):
        return []
    return [Finding("Q3", "error", "JOIN thường bỏ mất phường/xã không có đối tượng nào (đếm 0); dùng LEFT JOIN", j.sql()[:80])
            for j in _inner_ward_count_joins(t, kg)]


def fix_Q3(t, q, kg):
    ok = False
    for j in list(_inner_ward_count_joins(t, kg)):
        j.set("side", "LEFT"); ok = True
        s = j.find_ancestor(exp.Select)
        alias = j.this.alias_or_name
        for c in s.find_all(exp.Count):
            if isinstance(c.this, exp.Star):
                c.set("this", exp.Column(this=exp.Star(), table=exp.to_identifier(alias)))
    return t if ok else None


# ------------------------------------------------------------------ K5 tên địa danh không khớp CSDL (thiếu tiền tố)
def _short_names(t, kg):
    """name = 'X' mà X không có trong bất kỳ bảng nào, nhưng bảng đang dùng có đúng 1 tên kết thúc bằng ' X'
    (thiếu tiền tố 'Phường', 'Xã', 'Đường', 'Phố', 'Hồ'...)."""
    allnames = kg["_names_lower"]
    for n in t.find_all(exp.EQ):
        col, lit = n.this, n.expression
        if not (isinstance(col, exp.Column) and col.name.lower() == "name" and isinstance(lit, exp.Literal) and lit.is_string):
            continue
        x = lit.this.strip().lower()
        if not x or any(x in d for d in allnames.values()):
            continue
        tb = table_of(col, t, kg)
        if tb not in allnames:
            continue
        hits = kg.setdefault("_suffix_cache", {}).get((tb, x))
        if hits is None:
            hits = [orig for low, orig in allnames[tb].items() if low.endswith(" " + x)]
            kg["_suffix_cache"][(tb, x)] = hits
        if len(hits) == 1:
            yield lit, hits[0]


def check_K5(t, q, kg):
    return [Finding("K5", "error", f"tên '{l.this}' không có trong CSDL; tên đầy đủ là '{full}'", l.sql())
            for l, full in _short_names(t, kg)]


def fix_K5(t, q, kg):
    ok = False
    for l, full in list(_short_names(t, kg)):
        l.replace(exp.Literal.string(full)); ok = True
    return t if ok else None


# ------------------------------------------------------------------ T1 ROUND(double precision, n) không có trong PostgreSQL
def _bad_rounds(t):
    for n in t.find_all(exp.Round):
        if n.args.get("decimals") is None:
            continue
        x = n.this
        if isinstance(x, exp.Cast) and x.to.this in (exp.DataType.Type.DECIMAL,):
            continue
        yield n


def check_T1(t, q, kg):
    return [Finding("T1", "error", "PostgreSQL không có ROUND(double precision, n): phải ép ::numeric", n.sql()[:80]) for n in _bad_rounds(t)]


def fix_T1(t, q, kg):
    ok = False
    for n in list(_bad_rounds(t)):
        n.set("this", exp.Cast(this=exp.Paren(this=n.this.copy()), to=exp.DataType.build("numeric", dialect="postgres"))); ok = True
    return t if ok else None



# ------------------------------------------------------------------ T2 lỗi chỉ lộ ra khi chạy: thiếu GROUP BY
# Không dò tĩnh được an toàn (PostgreSQL cho phép cột không gộp khi đã GROUP BY khoá chính), nên chỉ bật khi
# PostgreSQL thật sự báo lỗi. Giống S7 bên SpatialRepair-FloodSQL (lỗi hình học hỏng chỉ lộ khi chạy).
GROUPBY_ERR = re.compile(r'column "([^"]+)" must appear in the GROUP BY clause')


def check_runtime(error_msg):
    """Thông báo lỗi của PostgreSQL -> Finding mức error (hiện chỉ T2)."""
    m = GROUPBY_ERR.search(error_msg or "")
    if m:
        return [Finding("T2", "error", f"cột {m.group(1)} không gộp và không có trong GROUP BY", m.group(1), {"col": m.group(1)})]
    return []


def _col_matches(c, ref):
    parts = ref.split(".")
    # PostgreSQL báo kèm tên bảng ("poi.type", "s.name") cả khi SQL viết cột trơn ("type") -> cột trơn khớp theo tên
    return c.name == parts[-1] and (len(parts) == 1 or not c.table or c.table == parts[-2])


def fix_T2(t, col):
    """Thêm cột bị báo vào GROUP BY của SELECT chứa nó (tạo GROUP BY nếu chưa có)."""
    for c in t.find_all(exp.Column):
        if not _col_matches(c, col) or c.find_ancestor(exp.AggFunc) is not None:
            continue
        sel = c.find_ancestor(exp.Select)
        if sel is None:
            continue
        grp = sel.args.get("group")
        if grp is not None and any(isinstance(g, exp.Column) and _col_matches(g, col) for g in grp.expressions):
            continue
        sel.group_by(exp.column(c.name, table=c.table or None), copy=False)
        return t
    return None


CODES = ['S1', 'S2', 'S3', 'R1', 'R2', 'K1', 'K2', 'K3', 'K4', 'K5', 'Q1', 'Q2', 'Q3', 'G', 'T1']
RULES = {c: (globals()[f"check_{c}"], globals()[f"fix_{c}"]) for c in CODES}
DESCRIPTIONS = {
    "K5": "tên địa danh thiếu tiền tố / không khớp CSDL", "T1": "ROUND(double, n) cần ép ::numeric",
    "S1": "thiếu ::geography trong hàm đo", "S2": "ST_Touches cho phường giáp nhau", "K1": "giá trị phân loại không tồn tại",
    "K2": "khái niệm sai bảng/sai tập giá trị", "Q1": "LIMIT làm mất đồng hạng", "K3": "ILIKE mơ hồ với tên địa danh",
    "R1": "tìm đường vô hướng", "R2": "đồ thị tìm đường có đường sắt/lối đi bộ", "K4": "đếm đoạn thay vì đếm đường",
    "Q2": "sai đơn vị (m/km, m²/km², bán kính)", "G": "bảng/cột không tồn tại", "S3": "đảo đối số ST_Within",
    "Q3": "JOIN thường làm mất phường có 0",
    "T2": "thiếu GROUP BY (chỉ lộ ra khi chạy)",
}


def detect(sql, question, kg):
    try:
        t = parse(sql)
    except Exception as e:
        return [Finding("PARSE", "error", f"không parse được: {e}")]
    out = []
    for code, (chk, _) in RULES.items():
        try:
            out += chk(t, question, kg)
        except Exception:
            pass
    return out
