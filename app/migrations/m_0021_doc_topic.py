"""事件加「专题」（2026-12-09，大杨要求）。

把若干事件归到同一条工作线上（例如「2026 医保基金自查自纠」），
打印中心据此出「专题册」：一个专题下的事件 + 各自拆出的任务，装订成一份。

只加列，不动既有数据：
    incoming_docs.topic VARCHAR(80) NOT NULL DEFAULT ''
老事件一律为空串（= 未归专题），打印时单列「（未归专题）」一档，便于回头补。

为什么不建字典表：专题是业务侧临时组合，跨年度、数量不定、常冒新主题；
做字典要配套后台增删改，收益不抵成本。表单用 datalist 补全已有专题即可复用写法。

重复执行安全（PRAGMA table_info 先查）。
"""

VERSION = "0.14"
NAME = "m_0021_doc_topic"
ORDER = 6

ADD_COLS = {
    "incoming_docs": {
        "topic": "VARCHAR(80) NOT NULL DEFAULT ''",
    },
}


def up(conn) -> None:
    for table, cols in ADD_COLS.items():
        existing = {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()}
        for col, ddl in cols.items():
            if col not in existing:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
