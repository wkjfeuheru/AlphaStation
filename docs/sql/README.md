# 数据库脚本范围

`p0_schema.sql` 只描述 P0 基线，供隔离复验使用。[初始迁移](../../src/finance_multiagent/infrastructure/persistence/migrations/versions/0001_p0_baseline.py) 读取同目录的独立 SQL 快照并校验 SHA-256。

当前结构见 [数据库设计](../04.数据库设计.md)。已有业务库沿用 Alembic 增量迁移，禁止使用基线脚本重建。跨过工作区记忆和定时任务迁移前，按 [实施计划](../07.实施计划.md) 完成备份、排空与副本核验。
