<div align="center">
  <img src="assets/icon.svg" alt="Dockit Icon" width="128" height="128" />
  <h1>Dockit</h1>
  <p>基于 Docker Compose 的跨平台容器环境启动器与 Profile 仓库管理工具</p>
</div>

---

## 1. 功能说明

- **Profile 仓库管理**：将容器环境（`Dockerfile`、`compose.yaml`、`profile.toml`）保存在独立 Git 仓库中；支持从本地仓库、GitHub `owner/repo`、HTTPS/SSH 安装、安装前预览（`--list`）、检查远端更新（`repo check`）、校验后更新（`repo update`）及卸载（`repo remove`）。
- **目录模式与全局模式、多实例隔离**：所有 Profile 均支持按当前项目目录运行（`workspace` 模式）或脱离目录运行（`-g` 全局模式，自动分配独立托管工作区），并可通过 `-n <NAME>` 在同一项目或全局下创建多个相互隔离的容器实例。
- **交互进入与单条命令执行**：`dockit` / `dockit shell` 进入交互 Shell，`dockit exec -- <命令>` 执行单条命令（非 TTY 自动附加 `-T` 并将启动日志定向至 `stderr`）；均支持 `-e` 注入会话变量、`-u` 指定用户、`--env-file` 传入环境文件，默认复用已有容器（`--rebuild` 显式重建）。
- **工作区与跨目录容器管理**：`dockit workspace` 查询目标工作区路径或列出全局托管工作区；`dockit ps` 列出本机所有 `dockit-*` 容器的 Profile、作用域、工作区与状态；`dockit stop` / `dockit down` 支持按参数、项目名、`--all` 或 `--orphans` 停止与清理；`dockit compose` 原样转发参数给 `docker compose`。
- **本地开发、协议校验与命令补全**：`dockit profile new` 生成标准模板目录，`--profile-dir` 直接试跑未提交的本地目录，`dockit profile validate` 校验清单与 Compose 配置；目标参数支持写在子命令前后，并提供 Zsh/Bash/Fish 动态补全。

---

## 2. 环境要求与安装

### 环境要求

- **Python**：3.12+
- **Git**：用于克隆、检查和更新 Profile 仓库
- **Docker 与 Docker Compose**：v2+（支持 `docker compose` 子命令）
- **uv**：用于安装隔离的命令行工具环境（[安装说明](https://docs.astral.sh/uv/)）
- **fzf**（可选）：用于多候选或未绑定目录时的交互筛选（支持按 ID 与描述检索）；未安装时使用终端数字编号选择

### 安装方式

1. **从本地源码目录安装到 `uv` 全局工具环境**：
   ```bash
   ./install.sh
   dockit --help
   ```
   Windows PowerShell 下可执行：
   ```powershell
   .\scripts\install.ps1
   ```
   - 发现 `uv` 工具目录之外的外部同名 `dockit` 冲突时会中止并提示路径，确认覆盖可执行 `./install.sh --force`（或 PowerShell `-Force`）。
   - **Shell 命令补全**：
     - **Zsh**（`./install.sh` 自动写入 `~/.local/share/zsh/completions/_dockit`）：确保 `~/.zshrc` 在 `compinit` 前已将该目录加入 `fpath`：
       ```zsh
       fpath=(${HOME}/.local/share/zsh/completions $fpath)
       autoload -Uz compinit && compinit
       ```
     - **Bash**：
       ```bash
       mkdir -p ~/.local/share/bash-completion/completions
       _DOCKIT_COMPLETE=bash_source dockit > ~/.local/share/bash-completion/completions/dockit
       ```
     - **Fish**：
       ```fish
       mkdir -p ~/.config/fish/completions
       _DOCKIT_COMPLETE=fish_source dockit > ~/.config/fish/completions/dockit.fish
       ```

2. **通过 Git 仓库地址安装**：
   ```bash
   uv tool install git+https://github.com/Forgo7ten/Dockit.git@main
   ```

3. **免全局安装直接运行（开发或临时使用）**：
   ```bash
   uvx --from . dockit --help
   uv run dockit --help
   ```

---

## 3. 快速上手

### 3.1 预览并安装 Profile 仓库

```bash
dockit repo add OWNER/my-profiles --list
dockit repo add OWNER/my-profiles --name personal
dockit repo list
dockit profile list
```

### 3.2 目录模式（默认实例与目录多实例）

```bash
cd /path/to/workspace/my-project
dockit init -p ubuntu

# 启动/复用当前项目的 default 容器实例，或在当前相对子目录执行单条命令
dockit
dockit exec -- pytest -q

# 针对同一份项目源码启动第二个独立命名容器实例
dockit -n py311

# 免提交试跑本地 Profile 目录，或传入环境文件、会话变量与临时执行用户
dockit --profile-dir /path/to/my-profiles/profiles/general/ubuntu --env-file ./dev.env shell -e DEBUG=1 -u root
```

### 3.3 全局模式（默认实例与全局命名实例）

```bash
# 在任意目录启动或复用 ubuntu 的全局 default 容器
dockit -g -p ubuntu

# 启动独立的全局命名容器（支持 -g -n exp1 或合并简写 -gn exp1）
dockit -gn exp1 -p ubuntu

# 向全局容器的托管工作区拷入文件并在容器内执行命令（参数写在子命令前后均可）
cp ./data.tar.gz "$(dockit workspace -g -p ubuntu --ensure)/"
dockit exec -g -p ubuntu -- ls -la

# 查看本机已创建的全局托管工作区目录（支持按 -p / -n 过滤）
dockit workspace --list
```

也可通过环境变量临时指定目标环境：

```bash
export DOCKIT_PROFILE="personal:general/ubuntu"
export DOCKIT_PROJECT_DIR="/path/to/workspace/my-project"
export DOCKIT_GLOBAL=1             # 1/true 开启全局模式，0/false 切回目录模式
export DOCKIT_INSTANCE_NAME="exp1" # 指定实例名称（默认 "default"）
```

### 3.4 查看状态、停止清理环境与调用原生 Compose

```bash
dockit workspace                    # 输出当前目标环境的宿主机工作区绝对路径
dockit workspace --list             # 列出磁盘上已存在的全局托管工作区目录
dockit workspace --prune            # 清理没有关联容器的全局托管工作区目录
dockit status -g -p ubuntu          # 查看目标环境的服务状态
dockit ps                           # 列出本机所有 dockit-* 环境的 Profile、Scope、工作区与异常标注
dockit bindings                     # 查看全局所有目录绑定状态（加 --prune 清理失效绑定）
dockit -g -p ubuntu compose logs -f # 向目标环境的 docker compose 原样传递参数
dockit stop -gn exp1 -p ubuntu      # 停止指定实例（也支持传 dockit-* 项目名或 --all）
dockit down -gn exp1 -p ubuntu      # 移除指定实例容器与网络（加 --purge 同步删全局托管工作区；也支持 --all / --orphans）
dockit doctor                       # 检查当前系统环境与依赖工具版本
```

---

## 4. 使用模板与脚手架创建自定义 Profile 仓库

本仓库的 [`profile-template` 分支](https://github.com/Forgo7ten/Dockit/tree/profile-template)提供独立的 Profile 仓库模板、`general/ubuntu` 示例与 `.agents/skills/dockit-profile-authoring/` 辅助编写 Skill：

```bash
git clone --branch profile-template --single-branch https://github.com/Forgo7ten/Dockit.git my-profiles
cd my-profiles
rm -rf .git
git init -b main

# 使用脚手架新建 Profile，免提交试跑并执行静态与 Compose 协议校验
dockit profile new ai/claude
dockit --profile-dir ./profiles/ai/claude shell --rebuild
dockit profile validate

# 提交后安装到 Dockit
git add -A && git commit -m "feat: 初始化自定义 Profile 仓库"
dockit repo add /path/to/my-profiles --name personal
```

完整字段与协议规范见 [docs/profile-spec.md](docs/profile-spec.md)。

---

## 5. 命令概览

目标选择参数 `-p`/`--profile`、`--profile-dir`、`--project-dir`、`-g`/`--global`、`-n`/`--name`、`--env-file` 支持写在根命令后，也支持写在 `shell`、`exec`、`workspace`、`status`、`stop`、`down` 子命令后（`init`/`unbind` 支持后置 `--project-dir`；`compose` 因原样透传参数，需将目标选择参数写在 `compose` 之前）。

| 命令 | 说明 |
|---|---|
| `dockit` / `dockit shell [-e KEY[=VAL]]... [-u USER]` | 进入目标容器环境（默认 `workspace` + `default` 实例） |
| `dockit -n NAME [shell]` | 在当前项目目录下进入独立命名容器实例 `NAME`（共享项目源码目录） |
| `dockit -g [-n NAME] -p ID [shell]` | 进入指定 Profile 的全局默认（`default`）或全局命名（`NAME`）容器 |
| `dockit --profile-dir DIR [shell]` | 临时加载本地未提交或独立目录中的 Profile 运行 |
| `dockit --env-file FILE ...` | 向目标环境的 `docker compose` 传递一个或多个环境文件 |
| `dockit shell --rebuild [-e ...] [-u ...]` | 重新构建镜像、强制重建目标服务容器后进入 |
| `dockit exec [OPTIONS] [--] CMD [ARGS...]` | 启动或复用目标服务并在对应工作目录下执行单条命令（支持 `-p`/`-g`/`-n`/`-e`/`-u`/`--rebuild`） |
| `dockit workspace [--ensure \| -l/--list \| --prune [-y/--yes]]` | 输出目标环境宿主机工作区路径、列出全局托管工作区或清理无关联容器的全局托管工作区 |
| `dockit init -p\|--profile ID [--project-dir DIR] [--force]` | 在全局 `config.toml` 中绑定目标目录与已安装 Profile |
| `dockit unbind [--project-dir DIR]` | 删除目标目录的全局绑定记录（若继承自父目录则提示对应祖先路径） |
| `dockit bindings [--prune]` | 查看全局所有项目绑定状态，或清理失效绑定 |
| `dockit status` | 查看当前目标环境的 Compose 服务状态 |
| `dockit ps` | 列出本机所有 `dockit-*` Compose 环境及其 Profile、`Scope`、工作区与异常标注 |
| `dockit stop [NAMES...] [--all]` | 停止目标环境，或按 `dockit-*` 项目名/`--all` 停止环境 |
| `dockit down [NAMES...] [--all] [--orphans] [--purge] [-y/--yes]` | 移除目标、指定项目名、`--all` 或 `--orphans` 环境的容器与网络（默认保留目录与卷；`--purge` 同步删除全局托管工作区） |
| `dockit [OPTIONS] compose [ARGS...]` | 向目标环境的 `docker compose` 原样传递参数；无参数或 `--help` 显示 Compose 帮助 |
| `dockit doctor` | 检查运行平台、配置/数据目录路径以及 `git`、`docker compose`、`fzf` 状态 |
| `dockit repo add SOURCE [--branch B] [--name N] [--list]` | 安装或预览远程/本地 Git Profile 仓库 |
| `dockit repo list` / `dockit repo ls` `[--path]` | 查看已安装仓库状态，或仅按行输出本地检出目录绝对路径 |
| `dockit repo check [NAME]` | 联网获取远端分支状态，检查是否有可用更新 |
| `dockit repo update [NAME \| --all] [--force]` | 校验目标提交协议合规后执行 `--ff-only` 快进（或 `--force` 强制对齐）更新 |
| `dockit repo remove [--force] NAME` / `dockit repo rm [--force] NAME` | 删除已安装仓库检出目录与登记记录 |
| `dockit profile list` / `dockit profile ls` `[--repo NAME]` | 列出全部或指定仓库中的有效 Profile |
| `dockit profile show ID` | 查看指定 Profile 的配置信息、服务名称与文件路径 |
| `dockit profile new ID [--repo-dir DIR]` | 在仓库 `profiles/<ID>/` 下创建标准 Profile 模板骨架 |
| `dockit profile validate [TARGET] [--offline]` | 校验本地目录、仓库或已安装 Profile 的清单与 Compose 协议合规性 |
| `dockit --help` / `dockit --version` | 查看帮助信息与版本号 |

---

## 6. 仓库结构与文档索引

```text
.
├── assets/
│   └── icon.svg             # 项目图标
├── pyproject.toml           # Python 包定义与依赖配置
├── install.sh               # Linux / macOS / WSL 本地源码安装脚本
├── scripts/
│   └── install.ps1          # Windows PowerShell 本地源码安装脚本
├── src/dockit/              # CLI 与核心业务模块源码（含 templates/profile/ 脚手架模板目录）
├── tests/                   # 单元测试与本地 Git / CLI 集成测试
└── docs/
    ├── guide.md             # 用户指南（详细用法、运行模式、Git/SSH/缓存与持久化配置教程）
    ├── profile-spec.md      # Profile 协议规范（目录结构、profile.toml、运行模式与挂载要求）
    ├── PRD.md               # 产品需求规格说明
    └── ARCHITECTURE.md      # 系统架构与模块实现说明
```

- **用户指南**：[docs/guide.md](docs/guide.md)
- **Profile 协议与模板**：[docs/profile-spec.md](docs/profile-spec.md) · [`profile-template`](https://github.com/Forgo7ten/Dockit/tree/profile-template)
- **需求与架构文档**：[docs/PRD.md](docs/PRD.md) · [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

---

## 7. 本地开发与测试

```bash
uv sync
uv run ruff check .
uv run pytest
uv build
```
