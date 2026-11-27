# Dockit 系统架构与实现说明 (ARCHITECTURE)

> **关联文档**：[AGENTS.md](../AGENTS.md) · [guide.md](guide.md) · [PRD.md](PRD.md) · [profile-spec.md](profile-spec.md)  
> **说明**：定义 Dockit CLI 的模块划分、数据结构、函数接口、存储路径编码、外部进程调用方式与测试覆盖范围。

---

## 1. 技术选型与分层结构

### 1.1 技术栈

| 组件 | 选型 | 用途 |
|---|---|---|
| 运行环境 | Python 3.12+ | 跨平台 CLI，使用标准库 `tomllib`、`json`、`pathlib`、`dataclasses`、`hashlib`、`subprocess` |
| 命令行框架 | `rich-click` / `click` | 命令组注册、前后置目标参数合并、`exec` 与 `compose` 原始参数保留、动态补全（含 Bash `:` 适配）及退出码透传 |
| 终端输出 | `rich` | 帮助信息与仓库/Profile/绑定/托管工作区/环境无边框空格对齐单行列表展示 |
| TOML 写入 | `tomli-w` | 序列化全局 `config.toml` |
| 交互选择器 | `fzf`（可选，未安装时使用 Click 数字编号输入） | 多候选选择与未绑定目录运行 `dockit` / `dockit exec` 时的环境选择 |
| 系统外部工具 | `git`、`docker` / `docker compose` (v2+) | 仓库克隆/快进或对齐合并/工作树检查、容器构建/启动/进入/挂载查询 |
| 开发与检查工具 | `uv`、`pytest`、`ruff` | 依赖管理与打包、单元与集成测试、代码静态检查 |

### 1.2 模块依赖图

```mermaid
flowchart TD
    subgraph Entry["CLI 入口与命令层 (src/dockit/cli.py & commands/)"]
        CLI["cli.py (根命令组 / 目标选项 / 退出码透传与 Bash 冒号补全适配)"]
        CmdEnv["commands/environment.py (shell / exec / workspace / init / unbind / bindings / status / ps / stop / down / compose / doctor)"]
        CmdRepo["commands/repo.py (add / list,ls / check / update / remove,rm)"]
        CmdProf["commands/profile.py (list,ls / show / new / validate)"]
    end

    subgraph Core["业务与协议处理层 (src/dockit/)"]
        Config["config.py (config.toml 读写 / 工作区解析 / 软链兼容与全局绑定清理)"]
        Repos["repositories.py (来源根校验与规范化 / repos.json 登记 / Git 克隆检查更新卸载)"]
        Profiles["profiles.py (profiles/ 扫描 / profile.toml 与本地目录加载 / 脚手架与 Compose 协议校验)"]
        Selector["selector.py (TTY 判断 / fzf 与数字选择 / 后缀、全局实例名与项目名动态补全)"]
        EnvCtx["environment.py (平台 OS,Arch,UID,GID / 作用域与实例名解析 / 统一五元组实例键 / 托管工作区管理)"]
        Compose["compose.py (托管工作区与数据目录按需创建 / Compose 参数拼接 / shell & exec / 批量与孤儿 stop,down / 全局 ps 解析)"]
    end

    subgraph Infra["基础工具层 (src/dockit/)"]
        Paths["paths.py (XDG 与 Windows 目录 / canonical_path / 存储路径段编码)"]
        Proc["process.py (参数列表 subprocess 调用 / stderr 管道隔离 / URL 认证信息隐藏)"]
        Errors["errors.py (DockitError 与取消异常)"]
    end

    subgraph External["外部命令与文件系统"]
        FS["本地文件系统 (config.toml / repos.json / repos/ / workspaces/ / data/)"]
        GitCLI["Git CLI (clone / fetch / worktree / merge --ff-only / checkout -B)"]
        DockerCLI["Docker & Compose v2 (up / exec / config / ps / stop / down / ls / inspect)"]
        FzfCLI["fzf (可选外部选择程序)"]
    end

    CLI --> CmdEnv
    CLI --> CmdRepo
    CLI --> CmdProf
    CLI --> Errors

    CmdEnv --> Config
    CmdEnv --> Repos
    CmdEnv --> Profiles
    CmdEnv --> Selector
    CmdEnv --> EnvCtx
    CmdEnv --> Compose

    CmdRepo --> Repos
    CmdRepo --> Selector

    CmdProf --> Repos
    CmdProf --> Profiles
    CmdProf --> Selector

    Config --> Paths
    Repos --> Paths
    Repos --> Proc
    Repos --> Profiles
    Profiles --> Paths
    Profiles --> Proc
    Selector --> Repos
    Selector --> Profiles
    Selector --> EnvCtx
    Selector --> Proc
    EnvCtx --> Paths
    EnvCtx --> Profiles
    Compose --> Paths
    Compose --> EnvCtx
    Compose --> Profiles
    Compose --> Proc

    Paths --> FS
    Config --> FS
    Repos --> FS
    EnvCtx --> FS
    Compose --> FS
    Proc --> GitCLI
    Proc --> DockerCLI
    Proc --> FzfCLI
```

---

## 2. 仓库目录结构

### 2.1 `main` 分支

```text
main/
├── AGENTS.md
├── LICENSE
├── README.md
├── install.sh                    # POSIX 本地源码安装脚本 (uv tool install)
├── pyproject.toml
├── uv.lock
├── assets/
│   └── icon.svg                  # 项目图标
├── docs/
│   ├── guide.md                  # 用户指南
│   ├── PRD.md                    # 产品需求文档
│   ├── ARCHITECTURE.md           # 系统架构与实现说明
│   └── profile-spec.md           # Profile 协议规范
├── scripts/
│   └── install.ps1               # Windows PowerShell 本地源码安装脚本
├── src/dockit/
│   ├── __init__.py               # 版本号定义
│   ├── __main__.py               # python -m dockit 入口
│   ├── cli.py                    # 根命令组、DockitBashComplete、目标选项、退出码透传与异常处理
│   ├── errors.py                 # DockitError 与 SelectionCancelledError
│   ├── paths.py                  # 数据根/配置根解析、本地路径语法判定、路径段编码与目录边界检查
│   ├── process.py                # run_process / run_capture / run_capture_bytes / URL 认证信息隐藏
│   ├── config.py                 # config.toml 原子读写、软链兼容工作区查找、init/unbind/bindings 清理
│   ├── profiles.py               # Profile 数据结构、profile.toml 与本地目录加载、脚手架与协议校验
│   ├── repositories.py           # 来源规范化、repos.json 原子读写、clone/check/update/remove
│   ├── selector.py               # 交互终端检测、Profile/实例名/项目名动态补全、fzf 与数字编号选择
│   ├── environment.py            # 宿主 OS/Arch/UID/GID、作用域与实例名解析、统一实例键、托管工作区枚举
│   ├── compose.py                # 托管目录与数据目录按需创建、Compose 调用、批量 stop/down、全局 ps 解析
│   ├── templates/profile/        # `dockit profile new` 包内静态脚手架模板文件（profile.toml/Dockerfile/compose.yaml/README.md）
│   └── commands/
│       ├── __init__.py
│       ├── environment.py        # 前后置参数合并、shell/exec、workspace、绑定、批量清理与诊断命令注册
│       ├── repo.py               # repo 子命令组注册与终端输出
│       └── profile.py            # profile 子命令组（list/show/new/validate）注册与终端输出
└── tests/
    ├── conftest.py
    ├── test_paths.py
    ├── test_config.py
    ├── test_profiles.py
    ├── test_repositories.py
    ├── test_selector.py
    ├── test_environment.py
    ├── test_compose.py
    ├── test_cli.py
    └── test_installer.py
```

### 2.2 `profile-template` 分支（独立 Git Worktree / Orphan 分支）

```text
profile-template/
├── README.md
├── .gitignore
├── .gitattributes
├── .agents/skills/
│   └── dockit-profile-authoring/
│       ├── SKILL.md
│       └── agents/openai.yaml
└── profiles/
    └── general/ubuntu/
        ├── profile.toml
        ├── Dockerfile
        ├── compose.yaml
        └── README.md
```

---

## 3. 核心数据结构与模块接口

业务模块遇到校验或执行错误时统一抛出 `DockitError(message: str, exit_code: int = 1)`，由 `cli.py` 捕获后打印到 `stderr` 并将 `exit_code` 原样返回给命令行入口 `main()`。

### 3.1 `errors.py` & `paths.py` & `process.py`

- `DockitError` / `SelectionCancelledError`：统一错误模型与选择取消退出码 `130`。
- `paths.py`：提供 `get_host_os`、`resolve_home`、`get_data_dir`、`get_config_dir`、`canonical_path`、`path_identity_key`、`is_valid_identifier_segment`、`looks_like_local_path`、`encode_path_segment`、`ensure_within_directory` 与 `atomic_write_text`。
- `process.py`：封装 `shell=False` 参数列表子进程执行、`stdout_to_stderr` 管道隔离、负信号退出码转换（`128 + sig`）与 URL 认证凭据脱敏。

### 3.2 `config.py` — 全局配置、工作区查找与绑定管理

- `load_config` / `save_config`：读写 `<config-dir>/config.toml`。文件不存在时返回空 `GlobalConfig` 且不创建文件。
- `has_explicit_project_dir`：检测 `--project-dir` 或 `DOCKIT_PROJECT_DIR`，用于与全局模式做互斥检查。
- `resolve_workspace`：按 `--project-dir` > `DOCKIT_PROJECT_DIR` > `find_bound_root(cwd)` > `cwd` 解析工作区根与绑定值（兼容原绑定目录迁移并建立软链接后的解析匹配）。
- `resolve_binding_target`、`bind_project`、`unbind_project`、`list_bindings`、`prune_invalid_bindings`：管理目录与完整 Profile ID 的绑定写入、移除、列表及失效清理。

### 3.3 `profiles.py` — Profile 扫描、本地加载、脚手架与协议校验

- `Profile` frozen dataclass：记录 `repo_name`、`repo_key`（相对 `<data-dir>` 路径或 `local-dir/<hash12>`）、`repo_source`、`repo_branch`、`id`、`description`、`compose_file`、`compose_relpath`、`service`、`shell`、`workdir`、`path` 及可选 `version`、`hosts`、`platforms`。
- `scan_repo_profiles`、`load_profile`、`load_local_profile_dir`、`validate_query_syntax` 与 `match_profiles`：递归扫描 `profiles/`，校验目录边界、标识符规范、`schema_version == 1`、`id`、`shell`、规范化后的 `workdir` 与 `hosts`，并执行完整 ID 或路径段后缀匹配；`load_local_profile_dir` 定位最近所属仓库 `profiles/` 根（或回退为独立目录加载）供 `--profile-dir`、`profile validate` 与 `dockit ps` 使用。
- `scaffold_profile`：通过 `importlib.resources` 读取包内 `src/dockit/templates/profile/` 目录下的独立模板文件，替换 `{{profile_id}}` 与 `{{title}}` 占位符后，供 `dockit profile new` 在目标仓库 `profiles/<id>/` 下生成 LF 换行的模板骨架。
- `validate_profile`：执行文本文件 LF 换行与自建 `Dockerfile` 无 `VOLUME` 指令静态检查；未传 `--offline` 时以独立哨兵路径调用 `docker compose config --format json`，核验目标 `service` 存在、工作区 `workdir` 通过 `bind` 挂载自 `${DOCKIT_PROJECT_DIR}`、无固定全局 `container_name`、允许 Named Volume / `bind` / `tmpfs` 并拦截 Compose 匿名卷。

### 3.4 `repositories.py` — 仓库登记、更新检查与快进/强制对齐合并

- 负责本地普通/bare Git 仓库根与远程 Git 源规范化、`repos.json` 登记、临时 worktree 协议预校验后的 `--ff-only` 快进更新（或显式 `force=True` 且工作区无未提交文件修改时的重置对齐）以及安全卸载（不触碰 `<data-dir>/workspaces/` 与 `<data-dir>/data/`）。

```mermaid
sequenceDiagram
    participant User as 用户终端
    participant RepoMod as repositories.py
    participant Git as Git CLI
    participant ProfMod as profiles.py

    User->>RepoMod: dockit repo update <name> [--force]
    RepoMod->>Git: 检查当前分支、工作区干净状态与 HEAD (old_rev)
    RepoMod->>Git: git fetch --no-tags origin +refs/heads/<branch>:refs/remotes/origin/<branch>
    RepoMod->>Git: git merge-base --is-ancestor 判定祖先关系
    alt HEAD == new_rev 且位于目标分支
        RepoMod-->>User: 已是最新，返回 0
    else 工作区有未提交修改 或 (未传 --force 且非快进)
        RepoMod-->>User: 报错拒绝更新，保留现有检出目录
    else 可快进更新 或 显式 --force
        RepoMod->>ProfMod: 读取当前检出目录已有 Profile 集合 (缺失 profiles/ 时记为空集)
        RepoMod->>Git: git worktree add --detach <tmp_dir> <new_rev>
        RepoMod->>ProfMod: scan_repo_profiles(<tmp_dir>, strict=True)
        RepoMod->>Git: git worktree remove --force <tmp_dir>
        alt 目标提交协议校验失败
            RepoMod-->>User: 报告具体文件错误，中止更新
        else 协议校验通过
            RepoMod->>Git: git merge --ff-only 或 git checkout -B <branch> <new_rev>
            RepoMod-->>User: 输出提交摘要、Profile 增删改与共享文件变更提示
        end
    end
```

### 3.5 `selector.py`、`environment.py` 与 `compose.py`

- `selector.py`：实现 `resolve_target_profile` 优先级控制、交互选择器以及 `complete_repo_name`（已安装仓库别名）、`complete_profile_id`（多级路径后缀）、`complete_instance_name`（已有全局实例名）与 `complete_project_name`（活跃/已停止 `dockit-*` 项目名）动态 Shell 补全。
- `environment.py`：
  - 作用域与实例名解析：`resolve_scope_and_instance` 分别解析作用域（`-g` / `DOCKIT_GLOBAL` -> `"workspace" | "global"`）与实例名（`-n` / `DOCKIT_INSTANCE_NAME` -> 默认 `"default"`）。
  - 统一实例键：`make_instance_key` 对五元组 `[scope, location_key, repo_key, profile_id, instance_name]` 取 SHA-256 前 12 位，统一生成 `<profile-slug>-<target-slug>-<inst-slug>-<hash12>`；`parse_instance_key`、`list_managed_workspaces` 与 `remove_managed_workspace` 负责托管工作区的精确归属关联与安全边界内删除。
  - `RuntimeContext`：包含 `scope`、`instance_name`、`instance_key` 与规范化 `env_files`，注入全部 13 个 `DOCKIT_*` 变量（构建上下文阶段不创建宿主机目录）。
- `compose.py`：
  - `_prepare_host_dirs_for_launch`：在 `enter_shell`、`exec_command` 及 `passthrough_compose` 的 `up`/`run`/`create` 启动前，于 `scope == "global"` 时创建托管工作区 `ctx.project_root`，并在 `compose.yaml` 非注释行引用 `DOCKIT_PROFILE_DATA_DIR` 时以当前宿主机用户创建 `ctx.profile_data_dir`（及静态子目录）。
  - `list_global_environments`：结合已安装与本地 `--profile-dir` Profile 映射及严格目标服务挂载匹配，按挂载源是否位于 `<data-dir>/workspaces/` 输出 `workspace (<inst>)` 或 `global (<inst>)` 并计算孤儿标记（`IsOrphan`），配合 `stop_projects` / `down_projects` 支撑跨目录管理与清理。

```mermaid
sequenceDiagram
    participant User as 用户终端
    participant CmdEnv as commands/environment.py
    participant Compose as compose.py
    participant Docker as docker compose

    User->>CmdEnv: dockit [shell | exec] [-g] [-n <name>] [-p <id> | --profile-dir <dir>] [--rebuild]
    CmdEnv->>CmdEnv: 合并前后置参数 -> 解析 (scope, instance_name) + Profile + RuntimeContext
    CmdEnv->>Compose: 按需准备全局托管工作区及 compose 引用的 DOCKIT_PROFILE_DATA_DIR
    alt rebuild == True
        CmdEnv-->>User: 提示重建可能中断容器内运行中的任务
        CmdEnv->>Compose: up -d --build --force-recreate <service> (stdout -> stderr)
    else rebuild == False
        CmdEnv->>Compose: up -d --no-recreate <service> (stdout -> stderr)
    end
    alt up 退出码 != 0
        Compose-->>CmdEnv: 返回非零退出码 (不执行 exec)
    else up 退出码 == 0
        Compose->>Docker: docker compose ... exec [-T] [-u <user>] [-e <var>...] -w <container_workdir> <service> <target_cmd...>
        Compose-->>CmdEnv: 原样返回 exec 退出码至 main()
    end
```

---

## 4. 参数转发与安装脚本实现

- **`RawArgsCommand`、`_merge_target_options` 与 `DockitBashComplete`**：`RawArgsCommand` 在正常调用时保留子命令后的原始参数列表（`exec` 内置通用 POSIX 短选项连写循环解析，`compose` 拦截误置于子命令后的顶层 `-p` 与 Dockit 定位选项），在 Shell 补全（`ctx.resilient_parsing`）与 `--help` 时启用完整 Click 参数解析；`_merge_target_options` 支持在根命令或子命令任意一侧传入目标选择参数并拦截冲突；`DockitBashComplete` 重组被 Bash `COMP_WORDBREAKS` 按 `:` 拆分的补全词。
- **安装脚本（`install.sh` 与 `scripts/install.ps1`）**：检查 `uv` 可用性及外部同名 `dockit` 冲突，执行 `uv tool install --force --reinstall`，并在 Zsh 下自动生成补全脚本。

---

## 5. 测试范围

| 测试文件 | 覆盖内容 |
|---|---|
| `test_paths.py` | Linux/macOS/WSL XDG 目录与 Windows 目录解析、`DOCKIT_*` 目录覆盖、路径段编码、目录越界拦截与原子写入 |
| `test_config.py` | 配置只读无副作用、非法格式拦截、软链迁移目录匹配、工作区与绑定目标优先级、`bindings` 状态汇总与 `--prune` 清理 |
| `test_profiles.py` | 多级目录扫描、嵌套清单拦截、`workdir` 斜杠规范化、脚手架生成、本地目录加载、Named Volume / `bind` / `tmpfs` 合规校验及匿名卷/固定 `container_name`/错误工作区源拦截 |
| `test_repositories.py` | 本地普通/bare 仓库识别、未初始化目录报错、同源防重、URL 凭据脱敏、`--list` 预览、`check`/`update [--force]`/`remove [--force]` 安全边界 |
| `test_selector.py` | 优先级检查、`fzf` 与数字编号选择、Bash 冒号补全、多级后缀/全局实例名/项目名动态补全及互斥抑制 |
| `test_environment.py` | 作用域与实例名解析、统一实例键 `<profile>-<target>-<instance>-<hash12>` 隔离、`--env-file` 解析、托管工作区边界保护与精确归属枚举 |
| `test_compose.py` | 普通进入与单次执行（`-e`/`-u`/管道隔离）、全局工作区与 `DOCKIT_PROFILE_DATA_DIR` 按需创建、`compose` 顶层 `-p` 保护、`dockit ps` 作用域与 `--profile-dir` 识别 |
| `test_cli.py` | 全命令路由、四种运行模式与短选项连写（`-gn`/`-gp`/`-uroot`）、前后置参数、`workspace --list` 过滤、`stop`/`down` 批量互斥、本地优先 `profile validate`、`main()` 退出码透传 |
| `test_installer.py` | `install.sh` 隔离环境源码安装、重复升级、外部冲突拦截与 `--force` 覆盖 |
