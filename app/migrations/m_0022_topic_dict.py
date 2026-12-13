"""事件专题建档（2026-12-09，大杨要求）。

背景：m_0021 给 incoming_docs 加过 topic 列，表单当时用 datalist 自由填写。
大杨指出真问题——手填打错一个字就裂成两个专题（「医保自查」/「医保基金自查自纠」），
打印专题册时凑不齐，事后还得逐条修。要求改成「先建档、再选择」。

于是专题搬进字典表 dict_items(kind='topic')：
    - 表单下拉只列已建档的专题，没有就现场新建（服务端自动建档）
    - 后台「字典维护 → 事件专题」可改名 / 停用，改名时同步历史事件

本迁移只做一件事：把**已有事件里用过的专题名**回填成字典项。
不回填的话，老事件的专题在下拉里选不到，一进编辑页保存就被静默清空。

幂等且保守：
    - 两张表缺一张就跳过（很老的库由 ensure_topic 在登记时逐步补）
    - 已存在的 code 不重复插入（NOT EXISTS 过滤）
    - 不删、不改任何事件数据
"""

VERSION = "0.14"
NAME = "m_0022_topic_dict"
ORDER = 7


def _has_table(conn, table: str) -> bool:
    row = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return bool(row)


def up(conn) -> None:
    if not (_has_table(conn, "dict_items") and _has_table(conn, "incoming_docs")):
        return
    conn.exec_driver_sql(
        """
        INSERT INTO dict_items (kind, code, label, sort, is_default, active, remark)
        SELECT 'topic', t.name, t.name, 0, 0, 1, '由历史事件的专题回填'
          FROM (
                SELECT DISTINCT TRIM(topic) AS name
                  FROM incoming_docs
                 WHERE topic IS NOT NULL AND TRIM(topic) <> ''
               ) AS t
         WHERE NOT EXISTS (
                SELECT 1 FROM dict_items d
                 WHERE d.kind = 'topic' AND d.code = t.name
               )
        """
    )
