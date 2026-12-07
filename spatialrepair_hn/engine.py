"""Bộ SỬA của SpatialRepair-HN (cùng thiết kế với SpatialRepair trên FloodSQL).

repair(sql, question, kg, executor) :
  1. Phát hiện  : detect() theo KG + câu hỏi (rules.py)
  2. Ứng viên   : mỗi mã lỗi -> một phép sửa cục bộ trên AST
  3. Tìm kiếm chùm (beam, tối đa 4 vòng): chỉ giữ ứng viên làm giảm số lỗi
  4. Kiểm chứng : hết lỗi theo KG, chạy được trên PostgreSQL và không làm kết quả đang có giá trị thành rỗng
  Lỗi chỉ lộ ra khi chạy (T2): nếu SQL gốc chạy lỗi, mỗi ứng viên cũng được chạy và thông báo lỗi của PostgreSQL
  được đổi thành mã lỗi (check_runtime) để tìm kiếm chùm sửa tiếp. SQL gốc chạy được thì không có bước này.
  5. Không đạt  : TỪ CHỐI, trả lại SQL gốc. Không gọi LLM.
"""
from dataclasses import dataclass, field
from spatialrepair_hn.rules import RULES, detect, parse, render, check_runtime, fix_T2


@dataclass
class RepairResult:
    sql_in: str
    sql_out: str
    changed: bool
    abstained: bool
    reason: str
    findings: list = field(default_factory=list)
    edits: list = field(default_factory=list)
    n_candidates: int = 0


def _errs(sql, q, kg):
    return [f for f in detect(sql, q, kg) if f.level == "error"]


def repair(sql, question, kg, executor=None, beam=4, max_depth=4, runtime=True):
    r0 = executor(sql) if executor is not None else None
    rt = runtime and r0 is not None and r0.get("status") == "error"     # chỉ khi SQL gốc chạy lỗi

    def errs_of(s):
        e = _errs(s, question, kg)
        if rt and not any(f.code == "PARSE" for f in e):
            r = executor(s)
            if r.get("status") == "error":
                e += check_runtime(r.get("error"))
        return e

    errs0 = errs_of(sql)
    if not errs0:
        return RepairResult(sql, sql, False, False, "không phát hiện lỗi -> giữ nguyên")
    if any(f.code == "PARSE" for f in errs0):
        return RepairResult(sql, sql, False, True, "không parse được -> từ chối", [f.__dict__ for f in errs0])
    frontier = [(render(parse(sql)), [], errs0)]
    seen, done, tried = {frontier[0][0]}, [], 0
    for _ in range(max_depth):
        nxt = []
        for cur, edits, errs in frontier:
            for code in dict.fromkeys(f.code for f in errs):
                fx = RULES.get(code, (None, None))[1]
                if code == "T2":
                    fx = lambda t, q, k, _f=next(f for f in errs if f.code == "T2"): fix_T2(t, _f.data["col"])
                if not fx:
                    continue
                try:
                    t2 = fx(parse(cur), question, kg)
                except Exception:
                    t2 = None
                if t2 is None:
                    continue
                s = render(t2)
                if s in seen:
                    continue
                seen.add(s); tried += 1
                e2 = errs_of(s)
                same = (lambda x: x.code == code and (code != "T2" or any(x.data == f0.data for f0 in errs if f0.code == "T2")))
                if len(e2) >= len(errs) and any(same(x) for x in e2):
                    continue
                (done if not e2 else nxt).append((s, edits + [code], e2))
        if done:
            break
        nxt.sort(key=lambda x: (len(x[2]), len(x[1])))
        frontier = nxt[:beam]
        if not frontier:
            break
    fd = [f.__dict__ for f in errs0]
    if not done:
        return RepairResult(sql, sql, False, True, "không có ứng viên hết lỗi -> từ chối sửa", fd, [], tried)
    done.sort(key=lambda x: len(x[1]))
    if executor is None:
        s, edits, _ = done[0]
        return RepairResult(sql, s, True, False, "đã sửa", fd, edits, tried)
    def empty(r):
        rows = r.get("rows") or []
        return not rows or all(v is None for row in rows for v in row)
    for s, edits, _ in done:
        r = executor(s)
        if r.get("status") != "ok":
            continue
        # không chấp nhận phép sửa làm kết quả đang có giá trị thành rỗng / NULL
        if r0.get("status") == "ok" and not empty(r0) and empty(r):
            continue
        return RepairResult(sql, s, True, False, "đã sửa (đã chạy thử)", fd, edits, tried)
    return RepairResult(sql, sql, False, True, "ứng viên không chạy được -> từ chối sửa", fd, [], tried)


class PgExecutor:
    """Chạy SQL chỉ-đọc trên PostgreSQL, có giới hạn thời gian, dùng để kiểm chứng ứng viên."""
    def __init__(self, dsn, timeout_s=20):
        import psycopg2
        self.con = psycopg2.connect(dsn); self.con.set_client_encoding("UTF8")
        self.con.set_session(readonly=True, autocommit=True)
        self.cur = self.con.cursor()
        self.cur.execute(f"SET statement_timeout = '{timeout_s}s'")
        self.cache = {}

    def __call__(self, sql):
        if sql in self.cache:
            return self.cache[sql]
        try:
            self.cur.execute(sql); rows = self.cur.fetchall()
            r = {"status": "ok", "rows": rows}
        except Exception as e:
            r = {"status": "error", "error": str(e).splitlines()[0]}
        self.cache[sql] = r
        return r
