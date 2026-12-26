# 达梦 DM8 本机安装步骤（Windows）

> 分工：**第 1~2 步你来做**（官网下载需登录账号、选版本、同意许可）；
> **第 3 步往后告诉我路径，我来接手**（校验、驱动、配置、迁移）。
> 环境：Windows 11 x86_64，项目实际 Python 为 **3.10.21**（conda `audit` 环境，见 README）。

## 当前接入状态（12-18 更新）

| 链路 | 代码 | 驱动 | 实例/数据 | 结论 |
|---|---|---|---|---|
| SQLite（占位） | 已接 | 内置 | 已有两个占位库 | 现在能跑，293 项测试全绿 |
| Oracle | 已接（`db/config.py` 的 `_oracle_connect`） | **已装** `oracledb 26.2.0` thin 模式，无需 Oracle 客户端 | 缺实例地址 + 账号 | 驱动已就绪，只差连接参数即可连真库 |
| 达梦 DM8 | 已接（`_dameng_connect`） | 缺 `dmPython`（依赖 DM8 客户端，需本机编译） | 缺实例 + 数据 | 按下面步骤装 |
| LLM 路由 | 已接 | 需 `AUDIT_LLM_API_KEY` | 缺 key | 给 key 即可真跑 |

> Oracle 驱动已验证：能加载、DSN 拼接正确、能走到真实连接尝试（无实例时报连接错误，不再报"驱动未安装"）。

---

## 第 1 步：下载安装包（你来做）

1. 打开达梦下载地址：https://eco.dameng.com/download/
2. 页面里找到「开发版（X86平台）」→ 点「下载」。
   - 开发版**免费试用 1 年**，功能完整（除集群），适合学习/开发，正合本项目。
   - 需要登录达梦账号；没有就注册一个（免费）。
3. 下载得到：`dm8_20250430_x86_win_64.zip`（或类似版本号）和对应的 SHA256 校验文件。
4. 顺手在同一页面下载「**达梦 Python 接口源码**」（页面底部资源下载区）——
   后面给 Python 3.10 编译 dmPython 要用，官网源码比 PyPI 的旧 wheel 新。

## 第 2 步：解压（你来做）

把 zip 解压到一个**纯英文、无空格**的路径，例如：

```
D:\dm8\dm8_20250430_x86_win_64\
```

解压后里面会有一个 `.iso` 文件。Windows 上**右键 ISO → 装载**，得到一个虚拟光驱，里面有 `setup.exe` 和 `bin/` 目录。

> 记下两个路径，装完告诉我：
> - 安装目录（默认 `C:\dmdbms` 或你自定义，比如 `D:\dmdbms`）
> - ISO 解压目录（里面有 `drivers\python\dmPython` 源码）

## 第 3 步：图形界面安装（你来做，或用命令行我来做）

**方式一：图形界面（推荐新手）**

1. 双击 `setup.exe`
2. 语言/时区：确定 → 开始 → 接受许可
3. key 文件：没有就跳过
4. 安装方式：选「典型安装」（全装）
5. 安装目录：默认 `C:\dmdbms`（建议就默认，或记下你改的路径）
6. 安装完成

**方式二：命令行初始化实例（更快，我可以远程指导）**

在 ISO 装载出的 `bin` 目录打开 cmd：

```cmd
.\dminit.exe path=D:\dm8\data port_num=5236 sysdba_pwd="Dameng@123" SYSAUDITOR_PWD="Dameng@123" log_size=256
.\dmserver.exe D:\dm8\data\DAMENG\dm.ini
```

看到 `SYSTEM IS READY` 就是起来了。端口 5236 是达梦默认。

> 密码你自己定，但**告诉我 host / port / user / password**，我好写连接配置。

## 第 4~6 步：我来接手（装完告诉我路径和连接信息）

你提供：安装目录、dmPython 源码目录、数据库的 host/port/user/password 后，我做：

- [ ] **校验安装包**（SHA256 比对，确认没下坏）
- [ ] **编译装 dmPython 给 Python 3.10**：用官网源码 `python setup.py install`
      （需要 VS2022 C++ 编译环境；若没有，我会告诉你装哪个）
- [ ] **配 `DM_HOME` / PATH 环境变量**（指向 `dmdbms\bin`，让驱动找到 DPI 动态库）
- [ ] **改 `db/config.py`**：把 internal/client 两个账户的 driver 从 sqlite 切到 dameng，填连接参数
- [ ] **DDL 方言转换**：`db/schemas/*.sql` 从 SQLite 改成达梦（TEXT→VARCHAR、REAL→NUMBER、FTS5→达梦全文索引、多态外键处理）
- [ ] **数据迁移**：把现有 24 案例 / 法规 / 标签迁到达梦，核对行数
- [ ] **回归验证**：跑 `verify_all.py`，确认查询层、Agent、页面在达梦上正常

---

## 现在你要做的

1. 去 https://eco.dameng.com/download/ 下载 **开发版 X86** + **Python 接口源码**
2. 按上面第 2、3 步装好
3. 把这几样告诉我：
   - 安装目录（如 `D:\dmdbms`）
   - Python 接口源码目录（如 `D:\dmdbms\drivers\python\dmPython`）
   - 数据库 host / port / user / password（默认 port=5236，user=SYSDBA）

剩下的交给我。
