# Dockit 用户指南

本文档说明 Dockit 的工作流程、安装与升级方式、仓库与容器管理命令（目录/全局模式与默认/命名实例），以及在自定义 Profile 中配置工作区、Git 身份、SSH 与数据持久化的具体做法。协议字段定义见 [profile-spec.md](profile-spec.md)，需求与架构说明见 [PRD.md](PRD.md) 与 [ARCHITECTURE.md](ARCHITECTURE.md)。

---

## 1. 工作流程概览

```mermaid
flowchart LR
    subgraph Host["宿主机工作环境"]
        WS["项目目录 (Workspace 模式)"]
        GWS["托管工作区 workspaces/ (Global 模式 -g)"]
        CFG["全局配置 (config.toml)"]
        DATA["已安装仓库 (repos.json & repos/)"]
    end

    subgraph CLI["dockit CLI"]
        RepoCmd["repo add / check / update / rm"]
        ProfCmd["profile ls / show / new / validate"]
        BindCmd["init / unbind / bindings"]
        RunCmd["dockit [-g] [-n NAME] [-p ID] / shell / exec / workspace / status / ps / stop / down / compose"]
    end

    subgraph Container["Docker Compose 容器环境"]
        Compose["compose.yaml + Dockerfile"]
        Workdir["容器工作目录 (默认 /data/workspace)"]
    end

    RepoCmd -->|"git clone / merge --ff-only"| DATA
    ProfCmd -->|"脚手架生成与协议校验"| DATA
    BindCmd -->|"管理目录到完整 Profile ID 映射"| CFG
    WS -->|"解析项目路径与相对子目录"| RunCmd
    GWS -->|"按全局实例分配独立工作区"| RunCmd
    CFG -->|"读取绑定关系"| RunCmd
    DATA -->|"加载 profile.toml"| RunCmd
    RunCmd -->|"注入 DOCKIT_* 变量并调用 docker compose"| Compose
    WS -.->|"type: bind 挂载"| Workdir
    GWS -.->|"type: bind 挂载"| Workdir
```

核心运行逻辑：

1. **安装或开发 Profile**：通过 `dockit repo add` 将包含一个或多个容器环境定义的 Git 仓库克隆到本机数据目录（开发阶段亦可用 `dockit profile new` 新建骨架，通过 `--profile-dir` 免提交试跑并执行 `dockit profile validate`）。
2. **选择运行模式与实例名（`-g` 与 `-n`）**：所有 Profile 统一支持 4 种组合——不传 `-g` 挂载当前宿主机项目目录（传 `-n <NAME>` 可对同一份项目源码启动多个独立容器），传 `-g` 脱离当前目录运行全局容器（传 `-gn <NAME>` 可启动多个相互隔离的全局容器与专属托管工作区）。
3. **启动进入或执行单条命令**：运行 `dockit` 进入交互 Shell，或运行 `dockit exec -- <命令>` 执行单条命令；默认以 `docker compose up -d --no-recreate <service>` 复用已有容器。

---

## 2. 安装、升级与环境检查

### 2.1 从本地源码安装

```bash
./install.sh
```

Windows PowerShell 下运行：

```powershell
.\scripts\install.ps1
```

- 脚本调用 `uv tool install` 将 `dockit` 安装到 `uv` 独立工具环境中（通常位于 `~/.local/bin` 或 `%USERPROFILE%\.local\bin`）。
- 安装前检查当前 `PATH` 中是否已有位于 `uv` 工具目录之外的外部同名 `dockit` 程序；发现外部冲突时打印路径并退出，确认覆盖可传 `./install.sh --force`（或 PowerShell `-Force`）。
- Zsh 下自动生成补全脚本至 `~/.local/share/zsh/completions/_dockit`（支持子命令、选项、仓库别名、Profile ID 多级后缀及 `-g -n <Tab>` 全局实例名动态补全）。Bash 与 Fish 用户可通过 `_DOCKIT_COMPLETE=bash_source` / `_DOCKIT_COMPLETE=fish_source` 手动生成补全脚本。

### 2.2 检查运行环境（`dockit doctor`）

```bash
dockit doctor
```

该命令只读输出当前 Python 版本、操作系统与架构、有效 `UID:GID`、配置目录与数据目录位置，以及 `git`、`docker`、`docker compose`、`fzf` 的可用状态，不会创建任何目录或配置文件。

---

## 3. 管理 Profile 仓库

```bash
# 预览与安装（支持 GitHub 简写、HTTPS/SSH URL、普通或 bare 本地 Git 仓库）
dockit repo add OWNER/my-profiles --list
dockit repo add OWNER/my-profiles --name personal
dockit repo add /path/to/my-profiles --branch main --name local

# 查看、检查更新、升级与卸载
dockit repo list
dockit repo ls --path
dockit repo check [NAME]
dockit repo update personal
dockit repo update --all
dockit repo update personal --force
dockit repo remove [--force] personal
```

- 本地仓库同样通过 `git clone --single-branch` 安装独立检出目录，源仓库未提交的修改不会进入已安装检出目录（未提交调试请使用 `--profile-dir`）。
- `repo update` 先在临时 worktree 中校验目标提交的所有 `profile.toml` 合规，默认执行 `--ff-only` 快进更新；当源仓库发生 `commit --amend` 或 `rebase` 导致分叉且检出目录无未提交文件修改时，可显式传入 `--force` 对齐远端分支。更新不会自动重启或重建运行中的容器。
- `repo remove` 默认拦截含未提交或未推送修改的检出目录（确认放弃可加 `--force`），且只删除 `repos/` 下的检出目录及 `repos.json` 登记项，不会删除容器、镜像、全局项目绑定或 `<data-dir>/workspaces/`、`<data-dir>/data/` 下的持久化数据。

---

## 4. 运行模式、目录绑定与容器操作

### 4.1 四种参数组合对比

| 参数组合 | 作用域 (`DOCKIT_SCOPE`) | 实例名 (`DOCKIT_INSTANCE_NAME`) | `DOCKIT_PROJECT_DIR` | 容器内初始目录 |
|---|---|---|---|---|
| 无 `-g` 无 `-n` | `workspace` | `default` | 宿主机项目根目录 | 随宿主机当前相对子目录自动切换 |
| 仅 `-n <NAME>` | `workspace` | `<NAME>` | 宿主机项目根目录（共享同一项目源码） | 随宿主机当前相对子目录自动切换 |
| 仅 `-g` | `global` | `default` | `<data-dir>/workspaces/<instance-key>` | 固定进入 `profile.workdir` 根目录 |
| `-g -n <NAME>`（或 `-gn <NAME>`） | `global` | `<NAME>` | `<data-dir>/workspaces/<instance-key>` | 固定进入 `profile.workdir` 根目录 |

**解析与选择优先级**：

- **Workspace 模式工作区根**：`--project-dir` > `DOCKIT_PROJECT_DIR` > 当前目录最近的已绑定祖先目录（含当前目录，兼容软链迁移路径） > 当前终端目录。不依赖 `.git` 目录，适合 AOSP 等多 Git 仓库工程。
- **目标 Profile**：`-p`/`--profile` 或 `--profile-dir`（两者互斥） > `DOCKIT_PROFILE` >（仅 Workspace 模式）当前工作区在 `config.toml` 中的绑定值 >（仅 `dockit` / `shell` / `exec` 交互终端下）弹出候选列表选择。任一层级显式指定的值无效时直接报错退出，不静默回退到下一级。

### 4.2 常用示例与向全局容器传输文件

目标选择参数（`-g`/`-n`/`-p`/`--profile-dir`/`--project-dir`/`--env-file`）既可放在 `dockit` 之后，也可直接放在 `shell`、`exec`、`workspace`、`status`、`stop`、`down` 子命令之后（`compose` 因原样透传参数，需将目标选择参数放在 `compose` 之前）：

```bash
# 1. 目录模式：默认实例、同一项目下的命名实例、会话环境变量与临时用户切换
cd /path/to/my-project
dockit init -p ubuntu
dockit                              # 进入 workspace (default)
dockit -n py311                     # 针对同一源码目录开启独立的 workspace (py311) 容器
dockit --env-file ./dev.env shell -e DEBUG=1 -u root

# 2. 全局模式：全局默认实例与全局命名实例
dockit -g -p ubuntu
dockit -gn exp1 -p ubuntu

# 3. 执行单条命令（非 TTY 自动附加 -T，容器启动输出自动定向至 stderr）
dockit exec -g -p ubuntu -- python3 --version
dockit exec -gn exp1 -p ubuntu -e FOO=1 -- bash -lc 'echo "$FOO"'

# 4. 显式重建镜像与目标服务容器
dockit shell --rebuild
dockit exec -g -p ubuntu --rebuild -- pytest -q

# 5. 查看状态、跨目录停止/移除或清理孤儿环境
dockit status -g -p ubuntu
dockit ps
dockit stop -gn exp1 -p ubuntu
dockit stop dockit-ubuntu-my-project-default-0123456789ab
dockit down -gn exp1 -p ubuntu --purge
dockit down --orphans
dockit down --all --yes

# 6. 列出或清理磁盘上保留的全局托管工作区（支持按 -p / --profile-dir / -n 过滤）
dockit workspace --list
dockit workspace -l -p ubuntu
dockit workspace --prune
```

**向全局容器传入/传出文件的常用方法**：

1. **通过 `dockit workspace` 在宿主机直接读写托管工作区（宿主机目录直拷，无需经过容器流转发）**：
   ```bash
   cp ./archive.tar.gz "$(dockit workspace -g -p ubuntu --ensure)/"
   cp ./sample.bin "$(dockit workspace -gn exp1 -p ubuntu --ensure)/"
   ```
2. **通过 `dockit compose cp` 拷贝到容器任意路径**：
   ```bash
   dockit -g -p ubuntu compose cp ./input.txt dev:/tmp/
   dockit -g -p ubuntu compose cp dev:/tmp/output.bin ./
   ```
3. **通过 `dockit exec` 管道流传输**：
   ```bash
   tar -cf - ./my_dir | dockit exec -g -p ubuntu -- tar -xf - -C /tmp
   ```

### 4.3 目录绑定管理（`init` / `unbind` / `bindings`）

```bash
dockit init -p ubuntu
dockit init -p aosp15 --project-dir /path/to/aosp --force
dockit bindings
dockit bindings --prune
dockit unbind
```

---

## 5. 存储目录与注入环境变量

### 5.1 默认配置与数据目录

| 运行系统 | 配置目录 (`DOCKIT_CONFIG_DIR`) | 数据目录 (`DOCKIT_DATA_DIR`) |
|---|---|---|
| Linux / macOS / WSL | `$XDG_CONFIG_HOME/dockit`（默认 `~/.config/dockit`） | `$XDG_DATA_HOME/dockit`（默认 `~/.local/share/dockit`） |
| Windows 原生 | `%APPDATA%\Dockit`（未设置时 `~/AppData/Roaming/Dockit`） | `%LOCALAPPDATA%\Dockit`（未设置时 `~/AppData/Local/Dockit`） |

- `<config-dir>/config.toml`：保存项目绝对路径到完整 Profile ID 的绑定表。
- `<data-dir>/repos.json` 与 `<data-dir>/repos/`：保存仓库登记信息与 Git 检出目录。
- `<data-dir>/workspaces/<instance-key>`：保存各个全局容器实例的托管工作区文件（可通过 `dockit workspace --list` 查看）。
- `<data-dir>/data/<instance-key>`：当 Profile 在 `compose.yaml` 非注释行引用 `DOCKIT_PROFILE_DATA_DIR` 时，按实例隔离保存的宿主机持久化数据目录。

### 5.2 CLI 自动注入给 Docker Compose 的环境变量

| 变量名 | 值说明 |
|---|---|
| `DOCKIT_PROJECT_DIR` | Workspace 模式为宿主机项目根目录；Global 模式为 `<data-dir>/workspaces/<instance-key>` |
| `DOCKIT_PROFILE` | 当前选中的完整 Profile ID（如 `personal:general/ubuntu`） |
| `DOCKIT_PROJECT_NAME` | 默认统一实例项目名 `dockit-<profile>-<target>-<instance>-<hash12>`（支持外部覆盖） |
| `DOCKIT_SCOPE` | 当前运行模式：`"workspace"` 或 `"global"` |
| `DOCKIT_INSTANCE_NAME` | 当前实例名（默认 `"default"`，支持外部环境变量或 `-n` 指定） |
| `DOCKIT_UID` / `DOCKIT_GID` | Linux/macOS 默认取当前用户 `uid`/`gid`，Windows 原生默认 `1000`；支持外部覆盖 |
| `DOCKIT_HOST_HOME` | 宿主机当前用户主目录路径（不自动挂载，供 Profile 按需引用） |
| `DOCKIT_HOST_OS` / `DOCKIT_HOST_ARCH` | 宿主机系统（`linux`/`darwin`/`windows`）与架构（`amd64`/`arm64` 等） |
| `DOCKIT_DATA_DIR` / `DOCKIT_CONFIG_DIR` | 管理器数据根与配置根绝对路径 |
| `DOCKIT_PROFILE_DATA_DIR` | `<data-dir>/data/<instance-key>`，可选的按实例隔离宿主机数据路径（映射到容器内的目标路径由各 Profile 在 `compose.yaml` 中自行指定；当 `compose.yaml` 非注释行引用该变量时，CLI 在启动前以当前宿主机用户创建对应目录） |

---

## 6. 自定义 Profile 常见配置方法

### 6.1 默认工作区映射配置

`profile.toml` 的 `workdir` 与 `compose.yaml` 的 `target` 必须写展开后的 POSIX 绝对路径（默认推荐 `/data/workspace`），不能写 `~`：

```toml
# profile.toml
schema_version = 1
id = "general/ubuntu"
description = "Ubuntu 22.04 environment"
compose_file = "compose.yaml"
service = "dev"
shell = ["/bin/bash", "-l"]
workdir = "/data/workspace"
```

```yaml
# compose.yaml（同一写法兼容全部四种目录/全局与默认/命名实例）
services:
  dev:
    working_dir: /data/workspace
    volumes:
      - type: bind
        source: ${DOCKIT_PROJECT_DIR:?project directory required}
        target: /data/workspace
        bind:
          create_host_path: false
```

### 6.2 配置 Git 用户名与邮箱

不要在 `Dockerfile` 中把个人姓名和邮箱写进镜像层，可按习惯任选以下方式：

1. **透传宿主机 Git 环境变量**：在 `compose.yaml` 中使用不带默认空串赋值的裸列表语法（不要写成 `GIT_AUTHOR_NAME: ${GIT_AUTHOR_NAME:-}`，否则未设置时会注入空串导致 `git commit` 报 `empty ident name`）：
   ```yaml
       environment:
         - GIT_AUTHOR_NAME
         - GIT_AUTHOR_EMAIL
         - GIT_COMMITTER_NAME
         - GIT_COMMITTER_EMAIL
   ```
2. **只读挂载宿主机 `~/.gitconfig` 并通过 `[include]` 引入**：将其只读挂载到辅助路径 `/run/host-gitconfig`，并在 `Dockerfile` 中初始化 `include.path`，避免工具写入 `~/.gitconfig` 时触发 `Read-only file system`：
   ```dockerfile
   RUN git config --file "/home/${DOCKIT_USER}/.gitconfig" include.path /run/host-gitconfig \
       && chown "${DOCKIT_UID}:${DOCKIT_GID}" "/home/${DOCKIT_USER}/.gitconfig"
   ```
   ```yaml
       volumes:
         - type: bind
           source: ${DOCKIT_HOST_HOME}/.gitconfig
           target: /run/host-gitconfig
           read_only: true
           bind:
             create_host_path: false
   ```

### 6.3 挂载 SSH 或转发 SSH Agent

1. **转发宿主机 SSH Agent**：
   - **Linux 原生环境**：本地桌面可直接挂载 `${SSH_AUTH_SOCK}`；远程 `ssh -A` 登录服务器时建议在登录脚本中将最新 `$SSH_AUTH_SOCK` 软链到固定目录再挂载，或重连后执行 `--rebuild` 刷新挂载：
     ```yaml
         environment:
           SSH_AUTH_SOCK: /run/host-services/ssh-auth.sock
         volumes:
           - type: bind
             source: ${SSH_AUTH_SOCK:?SSH_AUTH_SOCK is required}
             target: /run/host-services/ssh-auth.sock
             bind:
               create_host_path: false
     ```
   - **macOS（Docker Desktop）**：固定挂载内置转发路径 `/run/host-services/ssh-auth.sock`。
2. **只读挂载宿主机 `~/.ssh` 目录**：
   ```yaml
       volumes:
         - type: bind
           source: ${SSH_DIR:-${DOCKIT_HOST_HOME}/.ssh}
           target: /home/${DOCKIT_USER:-orz}/.ssh
           read_only: true
           bind:
             create_host_path: false
   ```

### 6.4 挂载编译缓存与非工作区数据持久化

工作区以外的缓存、数据库或工具状态由各 Profile 根据场景选择 **Docker Named Volume** 或**宿主机 Bind Mount**（构建期建议通过 `install -d -o "$DOCKIT_UID" -g "$DOCKIT_GID"` 预建 `$HOME` 下的挂载目标或父目录）：

```yaml
volumes:
  cargo_cache:

services:
  dev:
    environment:
      USE_CCACHE: "1"
      CCACHE_DIR: /home/${DOCKIT_USER:-orz}/.ccache
    volumes:
      # 1. 跨项目共享宿主机编译缓存（需宿主机预先 mkdir -p ~/.ccache）
      - type: bind
        source: ${CCACHE_DIR:-${DOCKIT_HOST_HOME}/.ccache}
        target: /home/${DOCKIT_USER:-orz}/.ccache
        bind:
          create_host_path: false
      # 2. 按实例隔离的 Docker Named Volume（适合高频小文件缓存或数据库，--rebuild 与 down 默认保留）
      - type: volume
        source: cargo_cache
        target: /home/${DOCKIT_USER:-orz}/.cargo
      # 3. 按实例隔离且需在宿主机直接访问的状态目录（CLI 在启动前自动以当前用户创建）
      - type: bind
        source: ${DOCKIT_PROFILE_DATA_DIR}
        target: /home/${DOCKIT_USER:-orz}/.local/share/tool-state
        bind:
          create_host_path: false
```

> 说明：`profile.toml` 的 `shell` 仅用于 `dockit` / `dockit shell` 交互进入，`dockit exec` 直接运行传入命令而不经过 `shell`（且 Ubuntu 默认 `~/.bashrc` 在非交互模式下会提前返回）。需要同时对 `dockit` 和 `dockit exec` 生效的工具链 `PATH` 与环境变量应写在 `Dockerfile` `ENV` 或 `compose.yaml` `environment` 中。

### 6.5 基于模板与脚手架创建、试跑和校验 Profile

```bash
# 1. 克隆模板分支并初始化为独立 Profile 仓库
git clone --branch profile-template --single-branch https://github.com/Forgo7ten/Dockit.git /path/to/my-profiles
cd /path/to/my-profiles
rm -rf .git
git init -b main

# 2. 使用脚手架新建 Profile，免提交本地试跑并通过 validate 校验
dockit profile new ai/claude
dockit --profile-dir ./profiles/ai/claude shell --rebuild
dockit profile validate ./profiles/ai/claude

# 3. 提交后安装到 Dockit
git add -A && git commit -m "feat: add custom profiles"
dockit repo add /path/to/my-profiles --name my
```
