# MigraSieve · SQLite 迁移彩排

**Will yesterday's client still work on tomorrow's database?** Replay parameterized reads and writes against a pair of snapshots. Inspect a text diff, save a standalone HTML report, or use the exit code in CI.

一张打印店的收据视图加上 `DISTINCT` 后，迁移成功，重复消费记录却被合并了。MigraSieve 把旧客户端真正会发出的 SQL 当成兼容性契约。即使表还在、查询也能跑，仍然可以发现返回行数、次序、类型和触发器行为的改变。

Python 3.11+ · 标准库 sqlite3 · MIT · 全程本地运行

## 60 秒复现

在仓库根目录运行。Windows 上如果使用 Python 启动器，可以将 `python` 换成 `py -3`。

```sh
python migrasieve.py --seed demo.sql breaking.sql contract.json --html report.html
```

第一个命令故意返回 **1**。打开新建的 `report.html` 查看完整报告。再试一次兼容方案。

```sh
python migrasieve.py --seed demo.sql compatible.sql contract.json --json
python -m unittest -v
```

| 旧客户端的动作 | `breaking.sql` 的结果 | 证据 |
| --- | --- | --- |
| 读取所有收据 | 发生变化 | 少了两条旧记录，多了一条新记录 |
| 读取前两项打印任务 | 发生变化 | 首行第 2 列发生变化 |
| 用旧版自助机提交作业 | 发生变化 | 触发器把写入计数从 1 改成 2，状态也不同 |
| 检查发票列名 | 一致 | 列名与列序相同 |
| 读取已完成任务 | 一致 | 结果仍是同一条记录 |

兼容方案把去重需求放进独立视图，保留原有收据语义。新增索引和视图仍会列在报告中，5 项检查全部通过。

## 带入自己的项目

```sh
python migrasieve.py --db snapshot.sqlite upgrade.sql my-checks.json --json
```

也可用 `python -m pip install .` 安装本地命令 `migrasieve`。仅使用自己信任的 SQL 和脱敏的开发快照。

```json
{
  "checks": [
    {
      "name": "旧自助机提交",
      "write": "INSERT INTO jobs(ticket, owner, copies) VALUES (?, ?, ?)",
      "write_params": ["T15", "Dee", 2],
      "query": "SELECT state FROM jobs WHERE ticket = :key",
      "params": {"key": "T15"},
      "mode": "bag"
    }
  ]
}
```

每个检查都要有唯一的 `name` 和一条 `query`。可选的 `write` 是一条先执行的 INSERT、UPDATE 或 DELETE，观察结果放在独立查询中。参数使用 JSON 数组或对象。每次试写都在单独的内存副本中提交，因而能捕捉提交时才触发的外键错误，试写之间互不污染。

| mode | 如何比较 | 适用场景 |
| --- | --- | --- |
| `bag`（默认） | 带重复次数的行集合，忽略顺序 | 账单、聚合前的数据 |
| `ordered` | 按位置比较，报告首个差异行和列号 | 有稳定 `ORDER BY` 的排行或分页 |
| `columns` | 只比较输出列名及顺序，不遍历所有数据 | 旧版 DTO 列映射 |

三种模式都检查列名、列顺序以及可选写入的 `total_changes` 增量。比较数据时区分 `NULL`、整数、浮点、文本和 BLOB。行值和原始数据库错误默认隐藏。`--show-values` 会输出截断样本及详细错误，仅适合本地排查。检查名称、列名和对象名仍然可见，请避免在这些名称中写入敏感内容。

## 执行模型

```mermaid
flowchart LR
    S["只读快照或 SQL 种子"] --> A["内存基线"]
    S --> B["同一快照 + 迁移"]
    A --> C["旧客户端读写"]
    B --> D["同一组读写"]
    C --> E["类型、列序、重复次数与写入计数"]
    D --> E
    E --> F["终端 / JSON / 离线 HTML"]
```

- `sieve_core.py` 通过 [SQLite backup](https://www.sqlite.org/backup.html) 取一次快照，在分支中执行脚本，检查完整性和外键。模式差异按对象名和定义文本报告，只作上下文。
- `sieve_report.py` 生成无网络依赖的报告，转义不可信字段。`--html` 只创建新文件，避免覆盖已有文件。
- `migrasieve.py` 负责 CLI。`--json` 给出版本号 `format: 1`、`exit_code`、`schema` 和逐项 `checks`。参数解析错误由 argparse 输出到标准错误。
- **退出码**　`0` 全部一致　·　`1` 检测到差异或迁移后客户端报错　·　`2` 无法得出结论，例如迁移失败、基线无效、读写文件失败或超出预算。混合结果以 2 为先。

## 范围与限制

- 面向小型开发库。单快照上限 64 MiB，单个结果集估算预算 8 MiB。默认每次读最多 10,000 行，约 500 万条 SQLite 虚拟机指令。可以调整 `--max-rows` 和 `--steps`。进度检查有粒度限制，这些预算无法保证进程峰值内存或运行时长。
- 脚本允许成对的事务语句。通过 [SQLite authorizer](https://www.sqlite.org/c3ref/set_authorizer.html) 限制 ATTACH、PRAGMA、扩展加载和虚拟表 DDL 等操作。此工具不提供恶意 SQL 沙箱。源连接以 `mode=ro` 打开，SQLite 在 WAL 模式下仍可能需要访问辅助文件。
- 契约覆盖面取决于数据和查询。避免使用随机数、当前时间及没有唯一排序键的有序检查。这里不模拟并发、锁争用或升级耗时，也不执行生产变更。
- `bag` 以计数器比较行，平均时间和占用空间随结果大小线性增长。写入检查额外复制一次数据库，换来提交语义与探针隔离。

## Development

Run `python -m unittest -v` from this directory. Tests cover typed duplicates, ordering, deferred constraints, source-file preservation, budget errors, report escaping and both example migrations. To contribute, include a minimal synthetic seed and a regression test. Please keep real database files out of issues and commits.

[MIT License](LICENSE)
