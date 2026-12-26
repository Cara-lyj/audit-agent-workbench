# 数据库 ER 图与表结构说明

> 目标部署库：达梦 DM8（当前实现为 SQLite，方言层已支持达梦/Oracle）。
> 两库物理隔离：`internal` = 内部案例库，`client` = 客户业务库，各自独立连接，无跨库外键。

## 一、内部案例库（internal）

16 张普通表 + 1 张 FTS 虚拟表。三条关系链：法规沿革链、案例事实链、溯源/标签链。

### ER 图（mermaid）

```mermaid
erDiagram
    source_doc ||--o{ case_record : "决定书出处"
    source_doc ||--o{ law_version : "法规出处"
    source_doc ||--o{ law_article : "条文出处"
    law_registry ||--o{ law_version : "版本沿革"
    law_version ||--o{ law_chapter : "章节"
    law_chapter ||--o{ law_article : "法条"
    case_record ||--o{ case_transaction : "凭证流水"
    case_record ||--o{ case_metric : "列报指标"
    case_record ||--o{ case_evidence : "证据"
    case_record ||--o{ case_violation : "违规定性"
    case_record ||--o{ case_sanction : "处罚"
    case_record ||--o{ case_topic : "主题"
    topic_registry ||--o{ case_topic : "分类"
    case_violation ||--o{ case_violation_article : "引用法条"
    law_registry ||--o{ case_violation : "定性法规"
    law_version ||--o{ case_violation : "当年适用版"
    law_article ||--o{ case_violation_article : "命中原文"
    tag_value ||--o{ entity_tag : "标注值"

    case_violation {
        string id PK
        string case_id FK
        string law_id FK
        string applied_version_id FK "当年适用版本"
        string current_version_id FK "现行版本"
        string article_no
        string legal_finding
    }
    case_record {
        string id PK
        string owner_entity "主体隔离：空=公开，非空=该主体私有"
        string source_id FK
    }
    entity_tag {
        string target_type PK "多态：case / law_version"
        string target_id PK
        string value_id FK_PK
    }
```

### 表清单与用途

| 分组 | 表 | 用途 |
|---|---|---|
| 溯源 | `source_doc` | 处罚决定书、法规全文的官方出处（含 URL、文号、发文机关） |
| 法规 | `law_registry` | 法规名称主表（10 部） |
| 法规 | `law_version` | 沿革节点（55 个版本），当年版/现行版都指向这里 |
| 法规 | `law_chapter` | 版本下的章 |
| 法规 | `law_article` | 章下的条，原文来自 `laws/raw/*.md` |
| 案例 | `case_record` | 案例主表（24 个），含 `owner_entity` 主体隔离字段 |
| 案例 | `case_transaction` | 凭证级流水 |
| 案例 | `case_metric` | 列报/实际/差异指标 |
| 案例 | `case_evidence` | 证据条目，`is_external` 标记外部证据 |
| 案例 | `case_violation` | 违规定性，**版本感知核心**：applied/current 两版本外键 |
| 案例 | `case_violation_article` | 定性引用的法条，`role` 区分 applied/current |
| 案例 | `case_sanction` | 处罚结果 |
| 分类 | `topic_registry` / `case_topic` | 主题分类（多对多） |
| 标签 | `tag_value` | 受控标签词表 |
| 标签 | `entity_tag` | 标签标注，多态外键指向 case 或 law_version |
| 检索 | `case_fts` | FTS5 全文检索虚拟表（达梦需改用达梦全文索引方案） |

### 版本感知的关键设计

`case_violation` 一条违规记录同时挂两个版本外键：

- `applied_version_id` → 案发当年适用版本
- `current_version_id` → 现行对应版本

再配 `evolution_note`（版本演变说明）、`current_note`（现行规定说明）、`case_violation_article.role`（当年条款 vs 现行条款）。这是"当年哪版 / 现在哪版 / 差在哪"三问能同时回答的数据基础。

## 二、客户业务库（client）

物理隔离，仅一张 DWD 明细表，与内部库无外键关联。

| 表 | 用途 |
|---|---|
| `dwd_transaction` | 一行一条业务记录；`entity_name` 为被审计主体，与 `case_record.owner_entity` 逻辑对应（跨库应用层关联，非数据库外键）；`extra_json` 保留甲方原始字段与整行原文 |

## 三、达梦部署注意点（待办，尚未执行）

1. 驱动未装：`dmPython` 当前未安装，需 `pip install dmPython`（需 DM8 客户端环境）。
2. 连接信息未提供：host / port(5236) / user / password / database 待填，写入环境变量 `AUDIT_DAMENG_*` 或 `db/config.py`。
3. 方言层已就绪：`db/dialect.py` 的 DAMENG 实现支持 `:N` 占位符、`FETCH FIRST N ROWS ONLY` 行数上限、达梦元数据查询。
4. DDL 需转换：`db/schemas/internal.sql` 是 SQLite 方言（TEXT/REAL、AUTOINCREMENT、FTS5），达梦需改写为 VARCHAR/NUMBER、序列、达梦全文索引。
5. `entity_tag` 多态外键、`case_fts` 虚拟表在达梦无直接对应，需专门处理。

> 状态：本文件仅完成 ER 图与结构梳理。达梦实例部署、驱动安装、DDL 转换、数据迁移均**未执行**，等连接信息与确认后再做。
