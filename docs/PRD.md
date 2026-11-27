# Dockit 产品需求文档 (PRD)

> **协议版本**：`schema_version = 1`  
> **关联文档**：[AGENTS.md](../AGENTS.md) · [guide.md](guide.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [profile-spec.md](profile-spec.md)  
> **说明**：所有 Profile 目录结构、`profile.toml` 字段、`DOCKIT_*` 环境变量及挂载要求均以 [profile-spec.md](profile-spec.md) 为唯一标准。

---

## 1. 项目定位与基本原则

Dockit 是基于 Docker Compose 的跨平台容器环境启动器与独立 Profile 仓库管理工具，可用于 AOSP、LineageOS、Linux Kernel、工具链编译、Claude/Codex、日常开发测试、逆向分析等容器环境。

**职责划分**：Profile 定义容器镜像、挂载与进入命令，Dockit 提供宿主机路径、作用域与多实例管理、用户身份变量与统一命令行入口，Docker Compose 执行实际容器操作。新增或修改具体环境只需维护对应的 Profile 仓库，不需要修改 Dockit 代码。

Python 包名与命令行入口统一为 `dockit`。所有 Profile 均支持**宿主机目录模式（Workspace）**与**脱离目录的全局模式（Global，`-g`）**，且两种模式下均支持默认实例（`default`）与任意命名实例（`-n <NAME>`）。

### 1.1 设计原则

1. **直接调用系统工具**：调用系统 Git 与 Docker Compose v2，使用 Click / Rich 处理命令行交互与输出。
2. **简化日常进入与执行，保留原生命令**：日常通过 `dockit` 进入交互环境、通过 `dockit exec` 执行单条容器命令；复杂操作通过 `dockit compose` 原样转发给 `docker compose`。
3. **资源独立管理**：已安装的 Profile 仓库、运行中的容器、本地镜像与持久化数据各自独立，更新或卸载仓库不会自动停止运行容器或删除用户数据。
4. **最小通用约定**：Dockit 只计算工作区路径、运行作用域与实例名、UID/GID、宿主平台信息和统一实例命名等通用变量；其余目录挂载（如 Git 配置、SSH、编译缓存、SDK）和容器初始化均由各个 Profile 自行配置。
5. **工作区统一挂载与持久化按需选择**：项目目录与全局托管工作区（`<data-dir>/workspaces/<instance-key>`）统一通过 `DOCKIT_PROJECT_DIR` 进行宿主机 Bind Mount；工作区以外的持久化方式由各 Profile 根据场景在宿主机 Bind Mount（含 `DOCKIT_PROFILE_DATA_DIR`）与 Docker Named Volume 之间选择，禁止无名匿名卷与自建 `Dockerfile` `VOLUME` 指令。
6. **按当前 Python 进程系统处理路径**：依据运行 Dockit 的 Python 所在系统决定路径格式与默认 UID/GID（WSL 内 Linux Python 按 Linux 处理）。
7. **明确报错而非隐式猜测**：当指定配置冲突、名称有歧义或远端分支分叉时，直接返回清晰的错误原因和处理方式，不自动替换环境或隐式覆盖用户修改。

### 1.2 功能范围

| 模块 | 功能范围 |
|---|---|
| 仓库管理 | 添加、安装前预览（`--list`）、列表（含 `--path`）、远端检查、快进或显式 `--force` 对齐更新（含变更摘要）、安全卸载（含 `--force`） |
| Profile 管理 | 安装仓库后递归发现全部有效 Profile、列表与详情查看、路径后缀简写匹配、目标架构不匹配提示、脚手架创建（`profile new`）、清单与 Compose 协议校验（`profile validate`）、本地未提交目录试跑（`--profile-dir`） |
| 容器操作 | 目录/全局模式与默认/命名实例的启动或复用进入（`dockit` / `shell`，支持 `-e`、`-u`、`--env-file`）、单条命令执行（`exec`，容器启动输出定向至 `stderr`）、显式重建（`--rebuild`）、`workspace [--ensure \| -l/--list \| --prune]` 工作区查询、枚举与无容器目录清理、`status`、全局 `ps`（含作用域与实例名、工作区、孤儿异常标注）、支持单目标/指定项目名/`--all`/`--orphans`/`--purge` 的 `stop` 与 `down`、`compose` 参数转发、`doctor` 环境检查 |
| 配置与选择 | 用户全局路径绑定管理（`init`/`unbind`/`bindings [--prune]`，兼容软链目标解析）、环境变量指定、命令行前后置灵活指定（`-p`/`--profile`、`--profile-dir`、`-g`、`-n`、`--project-dir`、`--env-file`）、动态补全（含 Bash `:` 适配与全局实例名补全）、`fzf` 或数字编号交互选择 |

---

## 2. 仓库分支职责

| 分支或仓库 | 职责说明 |
|---|---|
| `dockit` / `main` | 存放 Python CLI 源码、测试套件、安装脚本（`install.sh`、`scripts/install.ps1`）、项目文档与 `docs/profile-spec.md` 协议规范。 |
| `dockit` / `profile-template` | 独立分支的 Profile 仓库模板，包含 `general/ubuntu` 最小示例、`.gitattributes` 与 `.agents/skills/dockit-profile-authoring/` 辅助 Skill。 |
| 独立 Profile 仓库 | 用户或团队维护的本地或远程 Git 仓库，可按任意目录层级存放多个 Profile，支持多分支独立安装。 |

模板分支的 README 与 Skill 直接引用 `main` 分支的 `docs/profile-spec.md`。Skill 仅作为可选编写辅助，Dockit 在安装与运行仓库过程中不会执行 Skill 或宿主机脚本。

---

## 3. 核心使用流程与交互规则

### 3.1 安装 CLI 与添加 Profile 仓库

```bash
./install.sh
uv tool install git+https://github.com/Forgo7ten/Dockit.git@main

dockit repo add OWNER/my-profiles --list
dockit repo add OWNER/my-profiles --name personal
dockit profile list
```

- 安装包注册 `dockit` 命令行入口，支持子命令、选项、已安装仓库别名、Profile ID 多级路径后缀、已有全局实例名（`-g -n <Tab>`）及 `dockit-*` 项目名的动态 Shell 补全（内置 `DockitBashComplete` 处理 Bash `COMP_WORDBREAKS` 中的 `:` 分词）。
- 安装脚本（`install.sh`、`scripts/install.ps1`）在未传 `--force` / `-Force` 时检查 `PATH` 中是否已有位于 `uv` 工具目录之外的外部同名 `dockit` 可执行文件；发现外部冲突时输出路径并中止。`install.sh` 在检测到当前 Shell 为 `zsh` 时，自动生成补全文件至 `~/.local/share/zsh/completions/_dockit`。

### 3.2 目录模式与全局模式、默认实例与命名实例

```bash
# 1. 目录默认实例（workspace + default）
cd /path/to/workspace/android-15
dockit init -p aosp15
dockit
dockit exec -- make -j8

# 2. 目录命名实例（workspace + clean2，共享项目源码目录，容器环境独立）
dockit -n clean2

# 3. 全局默认实例（global + default，任意目录下跨目录复用同一容器）
dockit -g -p ubuntu
dockit exec -g -p ubuntu -- python3 --version

# 4. 全局命名实例（global + exp1，支持 -g -n exp1 或合并简写 -gn exp1）
dockit -gn exp1 -p ubuntu

# 查询全局容器托管工作区宿主机路径并拷入文件，或列出全部托管工作区
cp ./archive.tar.gz "$(dockit workspace -g -p ubuntu --ensure)/"
dockit workspace --list
```

- **作用域与实例名参数**：
  - `-g` / `--global`（或 `DOCKIT_GLOBAL=1|true|yes|on`）：将运行作用域从 `"workspace"` 切换为 `"global"`。
  - `-n` / `--name <NAME>`（或 `DOCKIT_INSTANCE_NAME=<NAME>`）：指定实例名（默认 `"default"`，须匹配 `[a-z0-9][a-z0-9_-]*` 且非 Windows 保留名）。`-n` 本身不隐式开启全局模式：不加 `-g` 为当前项目目录的命名实例，加 `-g`（如 `-gn <NAME>`）为全局命名实例。
- **工作区与持久化目录准备**：
  - Workspace 模式将宿主机项目根目录注入 `DOCKIT_PROJECT_DIR`，进入容器时保留当前终端相对子目录。
  - Global 模式为每个全局实例分配独立的 `<data-dir>/workspaces/<instance-key>` 作为 `DOCKIT_PROJECT_DIR`，仅在 `dockit` / `shell` / `exec`（及 `compose up/run/create`）启动前或 `dockit workspace --ensure` 时按需创建目录，进入容器时固定位于 `profile.workdir` 根目录。
  - 当 `compose.yaml` 非注释行引用 `DOCKIT_PROFILE_DATA_DIR` 时，CLI 在容器启动前以当前宿主机用户按需创建 `<data-dir>/data/<instance-key>`（及静态子路径）。
- `dockit shell` 与 `dockit exec` 均支持 `-e/--env KEY[=VAL]`、`-u/--user USER[:GROUP]` 及 `--env-file PATH`；`exec` 支持通用 POSIX 短选项连写（如 `-gn exp1`、`-gp ubuntu`、`-uroot`），非 TTY 下自动附加 `-T` 并将 `up -d` 输出定向至 `stderr`。
- 普通 `dockit` 与 `dockit exec` 固定使用 `--no-recreate` 复用已有容器；显式传入 `--rebuild` 时重建目标服务并保留宿主机挂载、全局托管工作区及 Named Volume 中的数据。

### 3.3 工作区解析、绑定管理与 Profile 优先级

- **互斥与目录边界**：
  - `-p`/`--profile` 与 `--profile-dir` 互斥；`-g`（及 `DOCKIT_GLOBAL=1`）与 `--project-dir`（及 `DOCKIT_PROJECT_DIR`）互斥；`-n <NAME>`（不含 `-g`）允许与 `--project-dir` 组合使用。
  - `init` 与 `unbind` 管理目录到已安装 Profile 的绑定关系，拒绝 `--profile-dir`、`--env-file`、`-g`（及 `DOCKIT_GLOBAL=1`）与 CLI `-n`（`unbind` 同步拒绝 `-p`）；根级与子命令级传入不一致选项值时直接报错。
  - `<data-dir>/workspaces` 及其子目录仅供全局模式使用，禁止作为 Workspace 模式项目目录或 `init` 绑定目标。
- **Workspace 模式工作区解析顺序**：`--project-dir` > `DOCKIT_PROJECT_DIR` > 最近已绑定祖先目录（含当前目录，兼容软链） > 当前目录。
- **绑定修改与全局管理**（`init`、`unbind`、`bindings`）：
  - `init` 与 `unbind` 的目标目录按 `--project-dir` > `DOCKIT_PROJECT_DIR` > 当前目录解析，不自动修改祖先目录绑定；若 `unbind` 目标目录无直接绑定但继承了父目录绑定，输出祖先绑定路径提示。
  - `dockit bindings` 只读列出全局 `config.toml` 中的所有绑定目录、完整 Profile ID 以及有效状态（`OK`、`directory missing`、`profile unavailable`）；`dockit bindings --prune` 清理失效绑定记录。
- **Profile 选择顺序**：
  - **Workspace 模式**：`-p`/`--profile` 或 `--profile-dir` > `DOCKIT_PROFILE` > 当前工作区在 `config.toml` 中的绑定值 > 仅 `dockit` / `dockit shell` / `dockit exec` 在交互终端列出全部可用 Profile 供选择。
  - **Global 模式**：忽略 `config.toml` 目录绑定，按 `-p`/`--profile` 或 `--profile-dir` > `DOCKIT_PROFILE` > 仅 `dockit` / `dockit shell` / `dockit exec` 在交互终端列出全部可用 Profile 供选择。
  - 任一层级已指定但无效时直接报错，**不自动切换为下一优先级**。

### 3.4 工作区查询、查看状态、批量清理与命令转发

- `dockit workspace [--ensure | -l/--list | --prune [-y/--yes]]`：默认只读输出目标环境宿主机工作区路径；`--list` 枚举磁盘上保留的全局托管工作区（支持 `-p`、`--profile-dir`、`-n` 过滤）；`--prune` 对比本机 `dockit-*` 容器，清理没有关联容器的 `<data-dir>/workspaces/<instance-key>` 目录（支持 `-p`、`--profile-dir`、`-n` 过滤，交互终端二次确认，非交互需 `-y/--yes`）。
- `dockit ps`：查询名称以 `dockit-` 开头的 Compose 项目（含已安装与 `--profile-dir` 本地试跑环境），展示 `Name`、`Profile`、`Scope`（`workspace (<inst>)` / `global (<inst>)`）、`Workspace` 与 `Status`（缺失工作区或不可用 Profile 自动标注 `workspace missing` / `profile unavailable`）。
- `dockit stop` 与 `dockit down`：既支持按单目标参数停止/移除指定实例，也支持跨目录传入一个或多个 `dockit-*` 项目名、`--all` 或 `dockit down --orphans`（单目标参数与项目名/批量标志互斥，防止误操作全机环境）；`dockit down --purge` 在移除容器成功后同时删除对应的全局托管工作区（仅限 `<data-dir>/workspaces/` 下目录，Workspace 模式下拒绝使用，且不删除宿主机项目目录；批量 `down` 及带 `--purge` 的操作在交互终端二次确认、非交互需 `-y/--yes`）。
- `dockit [OPTIONS] compose [ARGS...]`：在调用方当前工作目录下向目标环境的 `docker compose` 原样转发参数，并拦截误置于 `compose` 之后的顶层 `-p/--project-name` 或 Dockit 定位选项。

---

## 4. Repo 与 Profile 开发管理要求

- **来源识别顺序**：真实存在的本地 Git 仓库根目录（普通或 bare 仓库根，不向父目录回溯 `.git`） -> 显式本地路径或已存在非 Git 本地目录报错 -> GitHub `owner/repo` 简写 -> 标准 HTTPS / SSH / SCP Git 地址（终端与日志隐去认证信息）。
- **预览、检查、更新与卸载**：`repo add --list` 展示包含版本与平台摘要的预览列表后清理临时目录；`repo list [--path]` 离线查看；`repo check` 检查远端状态；`repo update [--force]` 在临时 worktree 完成协议校验后快进合并（或 `--force` 强制重置对齐）；`repo remove [--force]` 保护未提交/未推送修改，且不触碰容器、镜像、`config.toml`、`<data-dir>/data/` 与 `<data-dir>/workspaces/`。
- **Profile 模板生成与合规校验**：`dockit profile new <ID> [--repo-dir]` 生成包含 4 个标准文件的 Profile 模板目录；`dockit profile validate [TARGET] [--offline]` 支持校验单个目录、分类子树、整个仓库或已安装 Profile（源码仓库内执行优先匹配本地 `profiles/<ID>`），核验清单、LF 换行、自建 `Dockerfile` 无 `VOLUME` 指令及 Compose 工作区挂载与卷类型合规。

---

## 5. CLI 命令清单

目标选择选项 `-p`/`--profile`、`--profile-dir`、`--project-dir`、`-g`/`--global`、`-n`/`--name`、`--env-file` 支持放在根命令后，也支持放在 `shell`、`exec`、`workspace`、`status`、`stop`、`down` 子命令后（`compose` 需放在 `compose` 之前）。

| 命令 | 功能说明 |
|---|---|
| `dockit` / `dockit shell [-e KEY[=VAL]]... [-u USER]` | 进入目标容器环境（默认 `workspace` + `default` 实例） |
| `dockit -n NAME [shell]` | 进入当前项目目录的命名容器实例 `NAME` |
| `dockit -g [-n NAME] -p ID [shell]` | 进入指定 Profile 的全局默认（`default`）或全局命名（`NAME`）容器 |
| `dockit --profile-dir DIR [shell]` | 临时加载本地未提交或独立目录中的 Profile 运行 |
| `dockit --env-file FILE ...` | 向目标环境的 `docker compose` 传递一个或多个环境文件 |
| `dockit shell --rebuild [-e ...] [-u ...]` | 提示中断风险后重新构建镜像、重建目标服务并进入 |
| `dockit exec [OPTIONS] [--] CMD [ARGS...]` | 启动或复用（或重建）目标服务并在对应工作目录下执行单条命令（非 TTY 自动加 `-T`） |
| `dockit workspace [--ensure \| -l/--list \| --prune [-y/--yes]]` | 输出目标环境宿主机工作区路径、列出全局托管工作区或清理无关联容器的全局托管工作区 |
| `dockit init -p\|--profile ID [--project-dir DIR] [--force]` | 写入目标目录的全局绑定 |
| `dockit unbind [--project-dir DIR]` | 删除目标目录自身的全局绑定（若继承自父目录则输出提示） |
| `dockit bindings [--prune]` | 查看全局所有项目绑定状态，或清理失效绑定 |
| `dockit status` | 查看当前目标环境的 Compose 服务状态 |
| `dockit stop [NAMES...] [--all]` | 停止目标环境，或按 `dockit-*` 项目名/`--all` 停止环境 |
| `dockit down [NAMES...] [--all] [--orphans] [--purge] [-y/--yes]` | 移除目标、指定项目名、`--all` 或 `--orphans` 环境容器与默认网络（`--purge` 同步删除全局托管工作区） |
| `dockit ps` | 列出本机所有 `dockit-` 前缀 Compose 环境的 Profile、Scope、宿主机工作区与异常标注状态 |
| `dockit [OPTIONS] compose [ARGS...]` | 向当前目标环境原样转发 Docker Compose 命令；无参数或单参数 `--help`/`-h` 显示 Compose 帮助 |
| `dockit doctor` | 检查平台信息、目录路径、Git、Docker Compose 与 fzf 状态 |
| `dockit repo add SOURCE [--branch BRANCH] [--name NAME] [--list]` | 安装或预览远程/本地 Git Profile 仓库 |
| `dockit repo list` / `dockit repo ls` `[--path]` | 查看已安装仓库本地状态，或仅输出检出目录绝对路径 |
| `dockit repo check [NAME]` | 联网检查指定或全部仓库的远端分支状态 |
| `dockit repo update [NAME \| --all] [--force]` | 快进或强制对齐更新指定/全部仓库并输出变更摘要 |
| `dockit repo remove [--force] NAME` / `dockit repo rm [--force] NAME` | 卸载指定仓库检出目录与登记记录 |
| `dockit profile list [--repo NAME]` / `dockit profile ls [--repo NAME]` | 列出全部或指定仓库下的可用 Profile |
| `dockit profile show ID` | 查看指定 Profile 的来源、分支/Commit、配置字段与文件路径 |
| `dockit profile new ID [--repo-dir DIR]` | 在仓库 `profiles/<ID>/` 下生成标准 Profile 模板目录 |
| `dockit profile validate [TARGET] [--offline]` | 校验本地目录、分类目录、整个仓库或已安装 Profile 的协议合规性 |
| `dockit --help` / `dockit --version` | 查看帮助信息与版本号 |

---

## 6. 配置自由度、安全边界与模板 Skill

1. **环境变量继承与各 Profile 自主配置**：Dockit 继承当前终端进程环境变量并补充 `DOCKIT_*` 通用变量，不在 CLI 中写死 Git 身份、SSH 或编译缓存逻辑，工作区以外的持久化方案（宿主机 Bind Mount 或 Docker Named Volume）由各 Profile 按实际场景选择。
2. **默认最小权限与工作区约定**：常规 Profile 默认使用非 root 容器账户，仅挂载实际需要的宿主机目录，禁止在镜像构建层写入个人凭据或私钥。全局模式使用 `<data-dir>/workspaces/<instance-key>` 独立目录隔离，不默认挂载宿主机整个用户主目录。
3. **模板与辅助 Skill**：`profile-template` 分支提供 `.gitattributes`、`general/ubuntu` 示例以及 `.agents/skills/dockit-profile-authoring/`，统一遵循 `main` 分支 `docs/profile-spec.md`。

---

## 7. 验收标准

| 类别 | 验收条件 |
|---|---|
| 安装与入口 | 注册 `dockit` 命令入口并准确透传退出码；安装脚本支持本地源码安装且检测外部同名命令冲突；数据与配置独立于 `uv` 工具虚拟环境 |
| 来源与仓库管理 | 支持本地普通/bare Git 仓库根、GitHub 简写、HTTPS、SSH 及 `--branch`；`--list` 含摘要无残留预览；`check`/`update [--force]`/`remove [--force]` 不覆盖未提交修改且不删 `<data-dir>/workspaces/` 与 `<data-dir>/data/` |
| 运行作用域与多实例 | 所有 Profile 无需额外字段即支持 `workspace`/`global` 与 `default`/`<name>` 四种组合；统一实例键 `<profile>-<target>-<instance>-<hash12>` 取 SHA-256 前 12 位摘要隔离且总长 `<= 60` 字符；支持子命令前后传参、短选项连写（如 `-gn`/`-gp`）与动态补全 |
| 开发、校验与绑定 | 支持 `profile new`、`--profile-dir` 试跑与 `profile validate`（允许 Named Volume、Bind Mount 与 `tmpfs`，拦截匿名卷、自建 `Dockerfile` `VOLUME`、固定 `container_name` 及非 `${DOCKIT_PROJECT_DIR}` 工作区源）；`init` 禁止绑定托管目录与 `--profile-dir`，`unbind` 在子目录下提示父目录绑定；`workspace [--ensure \| --list \| --prune]` 正常工作 |
| 启动、执行与批量清理 | `dockit` 与 `dockit exec` 默认 `--no-recreate` 复用容器（支持 `-e`/`-u`/`--env-file`，`up` 输出隔离至 `stderr`）；`dockit ps` 区分展示 `workspace (<inst>)` 与 `global (<inst>)` 并标注孤儿状态；`stop`/`down` 支持项目名、`--all`、`--orphans`、`--purge`（仅删全局托管目录，拒绝 Workspace 模式）且拦截与 `-g`/`-n`/`-p` 的冲突组合；无边框单行列表输出，窄终端下不截断不折叠项目名且不触发特殊字符解析 |
