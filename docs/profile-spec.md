# Dockit Profile 协议

> **唯一规范位置**：Dockit 仓库 `main` 分支 `docs/profile-spec.md`  
> **协议版本**：`schema_version = 1`  
> **关联文档**：[AGENTS.md](../AGENTS.md) · [guide.md](guide.md) · [PRD.md](PRD.md) · [ARCHITECTURE.md](ARCHITECTURE.md)  
> **说明**：本文定义 Dockit CLI 与独立 Profile 仓库之间的文件结构、`profile.toml` 配置字段、运行模式与实例隔离、通用环境变量与挂载规范。模板仓库、编写 Skill 与设计文档统一以本文为准。

---

## 1. 适用范围及约定

Dockit 按本协议发现、校验和启动 Profile；具体应用、编译工具链与容器环境配置均在独立的 Profile 仓库中声明。

文中的「必须/禁止」为协议硬性要求或安全、隔离边界；「建议」为默认实践，可根据具体场景调整并在该 Profile 的 `README.md` 中说明原因。CLI 在安装与更新仓库时校验目录结构与 `profile.toml` 基础字段，并提供 `dockit profile validate` 执行静态与 Compose 配置校验；实际镜像构建与容器运行行为由 Docker Compose 和 Profile 维护者负责验证。

---

## 2. Profile 仓库目录结构

一个 Git 仓库可包含多个不同用途的 Profile：

```text
my-profiles/
├── README.md
├── .gitattributes
├── .gitignore
├── .agents/skills/                 # 可选，Profile 编写与检查辅助 Skill
│   └── dockit-profile-authoring/
│       └── SKILL.md
├── common/                         # 可选，共享 Dockerfile/脚本/资源
└── profiles/                       # 固定发现根目录
    ├── android/
    │   ├── aosp10/
    │   │   ├── profile.toml
    │   │   ├── Dockerfile
    │   │   ├── compose.yaml
    │   │   └── README.md
    │   └── aosp15/
    └── ai/
        └── claude/
            ├── profile.toml
            ├── Dockerfile
            ├── compose.yaml
            └── README.md
```

- 仓库根目录必须包含 `profiles/` 目录；允许空模板仓库（空目录需用 Git 跟踪占位文件保留），不需要额外的索引文件。
- 每个 Profile 由 `profiles/` 下的 `profile.toml` 标识，支持任意分类层级；分类目录本身不是 Profile，Profile 目录内部禁止再嵌套其他 `profile.toml`。
- 每个有效 Profile 必须包含 `profile.toml` 及其引用的 Compose 文件；直接使用现成镜像时无需 `Dockerfile`。建议每个 Profile 提供独立的 `README.md`。
- 同一仓库内的多个 Profile 可共享 `common/` 下的脚本或构建目录，但相对构建路径不得越出仓库根目录；用户通过环境变量传入的宿主机绝对路径（如 SDK、缓存目录）不受此限。
- Profile 配置文件、构建资源及容器内脚本必须提交到 Git。Dockit 安装与更新仓库只读取已提交内容，不读取源仓库未提交文件（开发调试期间可通过 `--profile-dir` 临时加载本地未提交目录）。重要用户数据不得存放在已安装仓库的本地检出目录内。
- 安装、预览、扫描、检查更新和卸载过程不会执行仓库中的任何宿主机脚本。

---

## 3. ID、运行模式与项目绑定

### 3.1 仓库别名、来源与 Profile ID

仓库别名在安装时确定（默认取来源末段名称去掉 `.git` 并转为小写，或由 `--name` 指定），在本机登记中唯一。仓库别名、Profile ID 的每个路径段以及容器实例名称只允许使用小写 ASCII 字母、数字、连字符和下划线（`[a-z0-9][a-z0-9_-]*`），首字符必须为字母或数字；禁止 `.`、`..`、空段、绝对路径、Windows 保留设备名及越出仓库根目录的符号链接。若默认推导出的别名不符合规则，CLI 会提示通过 `--name` 指定。同一来源的不同分支可指定不同别名共存；同一来源和同一分支不重复安装。

Profile ID 是该 Profile 目录相对于 `profiles/` 的 POSIX 路径（如 `android/aosp10`、`general/ubuntu`），`profile.toml` 中的 `id` 必须与该相对路径完全一致。完整 ID 格式为 `repo-name:profile-id`（如 `personal:android/aosp10`）。仓库物理存储目录与容器实例名根据规范化来源与分支计算，不将仓库别名直接用作物理删除路径。

名称匹配规则：

- 输入包含 `:` 时视为完整 ID，按仓库别名和 Profile 相对路径精确匹配。
- 输入不含 `:` 时，在所有已安装的有效 Profile 中匹配**完整路径段后缀**（如 `sm8250`、`qualcomm/sm8250`、`android/qualcomm/sm8250` 均可匹配 `android/qualcomm/sm8250`），不给予特定仓库默认优先级，也不做子串或模糊拼写匹配。
- 唯一命中时直接使用；命中多个候选时，交互终端打开选择器（`fzf` 优先，同时展示完整 ID、描述及版本/平台摘要；未安装 `fzf` 时使用数字编号输入），非交互调用返回歧义错误并列出全部候选完整 ID；无匹配时直接报错。
- 全局绑定保存解析后的完整 ID，读取绑定时只按完整 ID 精确匹配。

### 3.2 运行模式与多实例（`-g` 与 `-n`）

所有已安装 Profile（及通过 `--profile-dir` 加载的本地 Profile）统一支持由**位置作用域（`-g`/`--global`，环境变量 `DOCKIT_GLOBAL`）**与**实例名称（`-n`/`--name <NAME>`，环境变量 `DOCKIT_INSTANCE_NAME`，默认 `"default"`）**组合出的四种运行实例：

| 参数组合 | `DOCKIT_SCOPE` | `DOCKIT_INSTANCE_NAME` | `DOCKIT_PROJECT_DIR` 来源 | 容器内初始目录 |
|---|---|---|---|---|
| 无 `-g` 无 `-n` | `"workspace"` | `"default"` | 宿主机项目根目录 | 保留宿主机当前相对子目录 |
| `-n <NAME>` | `"workspace"` | `"<NAME>"` | 宿主机项目根目录（共享同一项目源码） | 保留宿主机当前相对子目录 |
| `-g` | `"global"` | `"default"` | 专属托管目录 `<data-dir>/workspaces/<instance-key>` | 固定为 `profile.workdir` 根目录 |
| `-g -n <NAME>`（或 `-gn <NAME>`） | `"global"` | `"<NAME>"` | 专属托管目录 `<data-dir>/workspaces/<instance-key>` | 固定为 `profile.workdir` 根目录 |

冲突与边界规则：

- `DOCKIT_GLOBAL` 支持 `1`/`true`/`yes`/`on` 启用全局模式、`0`/`false`/`no`/`off`/空串为目录模式，其余值报错；CLI `-g` 优先于环境变量。
- 实例名优先级：CLI `-n` / `--name` > `DOCKIT_INSTANCE_NAME` > `"default"`。
- 全局模式（`-g` / `DOCKIT_GLOBAL=1`）与显式目录参数（`--project-dir` / `DOCKIT_PROJECT_DIR`）互斥，同时传入时报错退出；而目录命名实例（仅传 `-n` 不传 `-g`）允许配合 `--project-dir` 使用。
- `<data-dir>/workspaces` 为全局模式专属托管工作区根目录，禁止将其或其子目录作为 Workspace 模式的 `project_root` 或 `dockit init` 绑定目标。

### 3.3 全局项目绑定与工作区解析

全局项目绑定保存在 `<config-dir>/config.toml`：

```toml
schema_version = 1

[projects]
"/path/to/workspace/aosp10" = "personal:android/aosp10"
"/path/to/workspace/app" = "agents:ai/claude"
```

`schema_version` 固定为整数 `1`，`projects` 为规范化绝对目录路径到完整 Profile ID 的映射。文件不存在时视为无绑定；格式损坏或版本未知时报错退出，不自动覆盖。

- **Workspace 模式工作区解析顺序**：`--project-dir` > `DOCKIT_PROJECT_DIR` > 当前目录最近的已绑定祖先目录（含当前目录，兼容原目录迁移后保留软链接的路径匹配） > 当前目录。显式指定的目录直接作为工作区根（目录必须存在且不得位于 `<data-dir>/workspaces` 内），跳过祖先目录绑定查找。不依赖 `.git` 推断工作区根。
- **Workspace 模式下的 Profile 选择顺序**：`-p` / `--profile` 或 `--profile-dir`（两者互斥） > 环境变量 `DOCKIT_PROFILE` > 当前工作区的全局绑定 > 仅 `dockit` / `dockit shell` / `dockit exec` 在交互终端打开候选选择（在同一绑定目录下执行 `dockit -n <NAME>` 直接复用该目录绑定的 Profile 启动命名实例）。`--profile-dir <DIR>` 直接加载本地未提交或独立目录中的 Profile 用于临时试跑，不写入 `repos.json` 或 `config.toml`。
- **Global 模式下的 Profile 选择顺序**：忽略 `config.toml` 目录绑定，按 `-p` / `--profile` 或 `--profile-dir` > 环境变量 `DOCKIT_PROFILE` > 仅 `dockit` / `dockit shell` / `dockit exec` 在交互终端打开候选列表确定。
- 任一层级指定了无效值时直接报错，不自动切换为下一优先级。`status`、`stop`、`down`、`compose`、`workspace`（未传 `--list`、`dockit-*` 项目名或批量标志时）无明确目标 Profile 直接报错，不自动弹出候选列表。
- **绑定写入、查看与移除**：`dockit init -p|--profile ID` 与 `dockit unbind` 管理宿主机目录到已安装 Profile 的绑定关系（不支持 `--profile-dir`、`--env-file`、`-g` / `DOCKIT_GLOBAL=1` 及 CLI `-n`；`unbind` 同步拒绝 `-p`）；目标目录按 `--project-dir` > `DOCKIT_PROJECT_DIR` > 当前目录确定（不自动修改祖先目录；若 `unbind` 目标目录无直接绑定但继承了父目录绑定，明确提示祖先路径）；同值重复执行直接成功，覆盖已有不同绑定需加 `--force`。`dockit bindings [--prune]` 查看或清理目录缺失、Profile 不可用的失效绑定。以上绑定命令均不调用 Docker。
- **工作区路径输出、枚举与清理**：`dockit workspace [--ensure]` 输出目标环境的宿主机工作区绝对路径（默认不创建目录，传入 `--ensure` 时按需创建全局托管工作区目录）；`dockit workspace -l|--list` 只读列出 `<data-dir>/workspaces` 下已存在的全局托管工作区及其对应的 Profile 与实例名（支持通过 `-p`、`--profile-dir`、`-n` 过滤）；`dockit workspace --prune [-y|--yes]` 对比本机 `dockit-*` 容器并清理没有关联容器的全局托管工作区目录（`dockit down --purge` 可在移除全局容器成功后同步删除对应的全局托管工作区，不触碰 Workspace 模式的宿主机项目目录）。

---

## 4. Profile 配置文件 `profile.toml`

```toml
schema_version = 1
id = "general/ubuntu"
description = "General interactive Ubuntu environment"
compose_file = "compose.yaml"
service = "dev"
shell = ["/bin/bash", "-l"]
workdir = "/data/workspace"

# 以下为可选字段
version = "1.0.0"
# hosts = ["linux", "darwin", "windows"]
# platforms = ["linux/amd64", "linux/arm64"]
```

| 字段 | 类型 | 必需 | 说明 |
|---|---|---|---|
| `schema_version` | integer | 是 | 当前仅支持 `1`；其他整数报错提示版本不兼容 |
| `id` | string | 是 | 与相对于 `profiles/` 的 POSIX 路径一致 |
| `description` | string | 是 | 环境用途简述，非空 |
| `compose_file` | string | 是 | Profile 目录内真实存在的相对 Compose 文件路径，禁止越出当前 Profile 目录 |
| `service` | string | 是 | 要启动和进入的 Compose 服务名，非空 |
| `shell` | array of strings | 是 | 非空字符串数组；首项为容器内可执行程序，其余为参数 |
| `workdir` | string | 是 | 工作区在容器内的 POSIX 绝对路径（推荐默认使用 `/data/workspace`，加载时自动规范化多余尾部 `/`），必须与 Compose 中的工作区挂载目标一致 |
| `version` | string | 否 | Profile 自定义展示版本号 |
| `hosts` | array of strings | 否 | 允许运行的宿主机系统子集（可选值：`linux`、`darwin`、`windows`）；省略时不限制。WSL 内 Linux Python 视为 `linux` |
| `platforms` | string array | 否 | 镜像目标架构说明（如 `linux/amd64`）；若声明且不含当前宿主机架构对应的目标平台，启动前向 `stderr` 输出非阻塞提示 |

`shell` 在容器内仅用于 `dockit` / `dockit shell` 交互进入，通过 `docker compose exec` 以参数数组方式执行，不是宿主机命令，不使用 `shell=True`。`dockit exec` 直接执行传入的目标命令，不经过 `profile.toml` 的 `shell`；因此 `dockit shell` 与 `dockit exec` 共用的工具链路径与固定环境变量应声明在 `Dockerfile` `ENV` 或 `compose.yaml` `environment` 中（动态登录脚本应放在 `/etc/profile.d/*.sh` 而非包含非交互提前返回守卫的 `~/.bashrc`）。

`workdir` 必须写完整的 POSIX 绝对路径，不能写 `~`、`.` 或 `..`。

---

## 5. 通用环境变量定义

Dockit 继承当前终端进程的所有环境变量，并向 `docker compose` 子进程设置以下 `DOCKIT_*` 变量（所有宿主机路径均为当前操作系统格式的绝对路径）：

| 变量 | 来源 | 用途 |
|---|---|---|
| `DOCKIT_DATA_DIR` | 支持外部覆盖；CLI 输出绝对路径 | 管理器数据根目录 |
| `DOCKIT_CONFIG_DIR` | 支持外部覆盖；CLI 输出绝对路径 | 管理器配置根目录（不自动挂载） |
| `DOCKIT_PROJECT_DIR` | Workspace 模式支持外部覆盖并输出项目根绝对路径；Global 模式固定输出 `<data-dir>/workspaces/<instance-key>` | 工作区 Bind Mount 来源路径 |
| `DOCKIT_PROFILE` | 支持外部指定；CLI 输出完整 ID | 当前选中的完整 Profile ID |
| `DOCKIT_PROJECT_NAME` | 支持外部覆盖；CLI 输出合法 Compose 项目名 | 容器实例名称 |
| `DOCKIT_SCOPE` | CLI 输出 | `"workspace"` 或 `"global"` |
| `DOCKIT_INSTANCE_NAME` | 支持外部指定；CLI 输出 | 容器实例名称（未指定时默认 `"default"`） |
| `DOCKIT_HOST_HOME` | CLI 计算当前用户主目录 | 供 Profile 按需引用宿主机主目录下文件（不自动挂载） |
| `DOCKIT_HOST_OS` | CLI 计算 | `linux` / `darwin` / `windows` |
| `DOCKIT_HOST_ARCH` | CLI 计算 | `amd64` / `arm64` 或小写 `platform.machine()` |
| `DOCKIT_UID` | 支持外部覆盖；CLI 输出十进制非负整数 | Linux/macOS 默认 `os.getuid()`，Windows 原生默认 `1000` |
| `DOCKIT_GID` | 支持外部覆盖；CLI 输出十进制非负整数 | Linux/macOS 默认 `os.getgid()`，Windows 原生默认 `1000` |
| `DOCKIT_PROFILE_DATA_DIR` | CLI 计算绝对路径 | `<data-dir>/data/<instance-key>`，可选的按实例隔离宿主机数据路径（映射到容器内哪个目标路径由 Profile 在 `compose.yaml` 中自行指定；当 `compose.yaml` 非注释行引用该变量时，CLI 在启动容器前以当前宿主机用户身份自动创建对应目录，未引用或执行只读命令时不创建目录） |

数据根与配置根默认位置：

| Python 运行环境 | 默认数据根 (`DOCKIT_DATA_DIR`) | 默认配置根 (`DOCKIT_CONFIG_DIR`) |
|---|---|---|
| Linux、macOS、WSL | `$XDG_DATA_HOME/dockit`（未设置或非绝对路径时 `~/.local/share/dockit`） | `$XDG_CONFIG_HOME/dockit`（未设置或非绝对路径时 `~/.config/dockit`） |
| Windows 原生 | `%LOCALAPPDATA%\Dockit`（未设置时 `~/AppData/Local/Dockit`） | `%APPDATA%\Dockit`（未设置时 `~/AppData/Roaming/Dockit`） |

### 5.1 统一实例键命名规则

所有运行模式与实例统一采用同一公式计算确定性实例键 `instance_key`：

- **哈希计算载荷**：`json.dumps([scope, location_key, repo_key, profile_id, instance_name], separators=(",", ":"), ensure_ascii=False)`（UTF-8 编码）取 SHA-256 前 12 位 `<hash12>`（其中 `scope` 为 `"workspace"` 或 `"global"`；`location_key` 在 Workspace 模式为 `path_identity_key(project_root)`，在 Global 模式固定为 `""`；`instance_name` 默认 `"default"`）。
- **可读实例键格式**：`<profile-slug>-<target-slug>-<inst-slug>-<hash12>`
  - `<profile-slug>`：Profile 末段名称清洗截断（最长 10 字符）；
  - `<target-slug>`：Global 模式固定为 `"global"`，Workspace 模式取宿主机项目目录名清洗截断（最长 12 字符）；
  - `<inst-slug>`：实例名清洗截断（最长 16 字符）；
  - 默认 `DOCKIT_PROJECT_NAME` 为 `dockit-<instance-key>`（总长度不超过 60 字符，满足 Docker 内置 DNS 主机名标签长度限制）。

### 5.2 Profile 自定义环境变量与凭据配置

各个 Profile 可自行约定所需的工具环境变量与挂载项（例如 `CCACHE_DIR`、Git 用户名/邮箱变量、`SSH_AUTH_SOCK`、`CLAUDE_CONFIG_DIR`、`QUALCOMM_SDK_DIR` 等）。用户可通过宿主机 Shell、`direnv`、`--env-file <文件>`（转发给 `docker compose --env-file`）、单次会话参数 `dockit shell/exec -e KEY[=VAL]`，或由 Profile 在 `compose.yaml` 中通过 `env_file` 引用宿主机路径来提供这些变量（Compose `--project-directory` 指向 Profile 所在目录，项目工作区根目录下的 `.env` 不会被隐式自动加载）。

容器内只能读取到该 Profile 在 `compose.yaml` 或 `Dockerfile` 中显式声明的变量与挂载。严禁将个人账号凭据、Token 或私钥直接写入仓库文件或构建进镜像层。

---

## 6. 启动、单次执行、复用与重建规则

- Profile 的目标服务需在启动后保持运行（如常驻服务或 `sleep infinity`），交互环境建议开启 `init: true`。
- 在 `dockit` / `dockit shell` / `dockit exec`（以及 `dockit compose` 执行 `up` / `run` / `create`）实际启动容器前：Global 模式自动创建托管工作区目录 `<data-dir>/workspaces/<instance-key>`；若 `compose.yaml` 非注释行引用了 `DOCKIT_PROFILE_DATA_DIR`，同时以当前宿主机用户创建 `<data-dir>/data/<instance-key>`（及其静态子目录）。`status`、`ps`、`stop`、`down`、`doctor` 及不带 `--ensure` 的 `workspace` 不自动创建目录。
- 普通 `dockit` / `dockit shell`：执行 `docker compose ... up -d --no-recreate <service>`（标准输出重定向至 `stderr` 以保持管道干净），首次运行时允许 Compose 自动构建或拉取镜像，已有容器（含已停止容器）直接复用，随后执行 `docker compose ... exec [-u <user>] [-e <var>...] -w <workdir> <service> <shell...>`。`up` 失败时不执行 `exec`；退出 Shell 后不自动停止容器。
- 单条命令 `dockit exec [OPTIONS] [--] <command...>`：先按相同规则执行 `up -d`（默认 `--no-recreate`，带 `--rebuild` 时为 `--build --force-recreate`），随后执行 `docker compose ... exec [-T] [-u <user>] [-e <var>...] -w <workdir> <service> <command...>`（非交互终端下自动加 `-T`）。
- 容器 `entrypoint` 仅在容器启动时执行一次，且 `up -d` 返回后立即执行 `exec`，因此不应在 `entrypoint` 中做耗时的动态用户创建或 `USER root` 运行时降权；常规镜像应在构建期完成非 root 用户与挂载父目录创建并设置 `USER`。
- `dockit shell --rebuild` 与 `dockit exec --rebuild`：执行 `docker compose ... up -d --build --force-recreate <service>`。仓库更新与普通启动不会隐式触发重建。

---

## 7. Compose、挂载及持久化要求

### 7.1 基础示例

```yaml
services:
  dev:
    build:
      context: .
      dockerfile: Dockerfile
      args:
        - DOCKIT_UID=${DOCKIT_UID:-1000}
        - DOCKIT_GID=${DOCKIT_GID:-1000}
        - DOCKIT_USER
    init: true
    command: ["sleep", "infinity"]
    working_dir: /data/workspace
    volumes:
      - type: bind
        source: ${DOCKIT_PROJECT_DIR:?project directory required}
        target: /data/workspace
        bind:
          create_host_path: false
```

### 7.2 挂载与数据持久化规则

- **工作区目录统一挂载（必须）**：所有 Profile 必须将 `${DOCKIT_PROJECT_DIR}` 通过宿主机 Bind Mount 挂载到容器内等于 `workdir` 的目标路径（推荐默认为 `/data/workspace`，并建议设置 `bind.create_host_path: false`）。该写法统一兼容目录默认/命名实例与全局默认/命名实例，并供 `dockit ps` 识别目标工作区。
- **非工作区数据持久化（按场景选择宿主机挂载或命名卷）**：编译缓存、包管理缓存、数据库文件或容器内私有状态等非工作区数据，由各 Profile 根据实际需求选择持久化方式（临时内存盘亦可使用 `tmpfs`）：
  - **宿主机 Bind Mount**（如 `${DOCKIT_HOST_HOME}/...`、自定义宿主机目录或按实例隔离的 `${DOCKIT_PROFILE_DATA_DIR}`）：适合需要在宿主机直接浏览、备份或跨容器共享的文件。`DOCKIT_PROFILE_DATA_DIR` 没有固定容器映射目标，由需要它的 Profile 在 `compose.yaml` 中自行指定容器内 `target` 路径。
  - **Docker Named Volume**（Compose 顶层 `volumes:` 声明并在服务中挂载的命名卷）：适合跨平台高频小文件 I/O、数据库目录或无需在宿主机直接浏览的容器私有状态。由于每个实例具有独立的 `DOCKIT_PROJECT_NAME`（`dockit-<instance-key>`），且 `dockit shell --rebuild` 与 `dockit down` 均不附带 `-v` / `-V` 删卷标志，Named Volume 会自动按实例隔离并在重建或 `down` 后保留（如需连同卷一并销毁，可执行 `dockit compose down -v`）。
- **禁止项**：禁止在 `compose.yaml` 中声明无卷名的匿名卷（Anonymous Volume，重建或 `down` 后会导致数据丢失与孤儿卷残留）；禁止在 Profile 自建的 `Dockerfile` 中编写 `VOLUME` 指令（基础镜像自带的 `VOLUME` 不受限制，建议在 `compose.yaml` 中按需挂载命名卷或宿主机目录覆盖）；禁止硬编码不随 `${DOCKIT_PROJECT_NAME}` 隔离的固定 `container_name`，也不应让不同 UID/GID 构建的镜像共用同一固定可变标签。
- 按实际用途添加额外挂载（如只读挂载 `~/.gitconfig`、`~/.ssh`、转发 `SSH_AUTH_SOCK`、挂载 `~/.ccache`、`DOCKIT_PROFILE_DATA_DIR` 或 Named Volume），不要求无关 Profile 挂载这些目录。挂载宿主机上应当预先存在的目录（如 `${DOCKIT_PROJECT_DIR}` 或外部 SDK 目录）时，建议设置 `bind.create_host_path: false`，需要在宿主机预先创建的目录应在该 Profile 的 `README.md` 中写明。

---

## 8. 跨平台与安全要求

- 常规 Profile 应在构建期创建非 root 容器用户并设置 `ENV LANG=C.UTF-8`，通过 `DOCKIT_UID` / `DOCKIT_GID` 对齐宿主机文件权限。`useradd` 应携带 `--no-log-init`（避免企业大 UID 环境生成大体积稀疏日志）；遇到基础镜像已有同 GID 组时可复用，遇到基础镜像内置非零 UID 占位账户（如 `ubuntu:24.04` 的 `1000` 用户）时应改名/调整该账户使其 UID 与 `DOCKIT_UID` 一致；`Dockerfile` 内修改目录属主应统一使用数值 `"${DOCKIT_UID}:${DOCKIT_GID}"`（避免复用系统组时不存在同名组而报错），并预先以该属主创建 `$HOME` 下的挂载父目录（如 `~/.cache`、`~/.config`）。不允许 `DOCKIT_UID=0` 时给出清晰报错提示，禁止对宿主机工作区执行 `chmod 777` 或递归 `chown -R`。
- 默认不启用 `root`、`privileged`、Host Network、Docker socket 挂载或整目录宿主机 Home 挂载；确因硬件调试或特殊网络需要开启时，由对应 Profile 显式声明并在 `README.md` 说明影响。
- Profile 仓库建议使用如下 `.gitattributes` 保证容器内脚本与配置文件使用 LF 换行，并通过 `Dockerfile` `COPY --chmod=755` 或 `chmod` 赋予脚本可执行权限：

```gitattributes
* text=auto
Dockerfile* text eol=lf
*.sh text eol=lf
*.yaml text eol=lf
*.yml text eol=lf
*.toml text eol=lf
```

---

## 9. 协议校验与演进

- Dockit CLI 在仓库安装、更新与扫描时校验 `profiles/` 结构、`profile.toml` 字段与引用文件边界，不在安装仓库时自动构建镜像。Profile 作者可通过 `dockit profile new <category/name>` 创建标准骨架，通过 `dockit --profile-dir <dir>` 免提交试跑本地目录，并通过 `dockit profile validate [path_or_id] [--offline]` 执行清单、LF 换行符、自建 `Dockerfile` `VOLUME` 指令及（未传 `--offline` 时）`docker compose config --format json`（含 `${DOCKIT_PROJECT_DIR}` 工作区挂载、Named Volume / `bind` / `tmpfs` 挂载类型检查、匿名卷与固定 `container_name` 拦截）校验。
- Profile 作者与辅助 Skill 使用 `docker compose config` 验证变量插值与挂载配置；在具备 Docker 环境且经授权时，使用独立测试目录验证非 root 身份、工作区读写、普通进入容器复用以及重建后的数据保留，未实测平台在 `README.md` 中如实注明。
- 协议变更须先更新 `main` 分支 `docs/profile-spec.md`；发生不兼容字段调整时递增 `schema_version`。

参考文档：[Compose CLI](https://docs.docker.com/reference/cli/docker/compose/) · [Compose up](https://docs.docker.com/reference/cli/docker/compose/up/) · [环境变量插值](https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/) · [Bind mounts](https://docs.docker.com/engine/storage/bind-mounts/) · [Volumes](https://docs.docker.com/engine/storage/volumes/)
