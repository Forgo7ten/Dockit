# Dockit Profile 仓库模板

这是 Dockit 的 `profile-template` 分支，可直接复制为个人或团队的独立 Profile Git 仓库。一个仓库中可以按目录存放多个不同用途的容器环境（例如 `profiles/general/ubuntu/`、`profiles/android/aosp15/`、`profiles/ai/claude/`），不包含 Dockit CLI 代码。

## 协议文档位置

Profile 协议规范定义在 Dockit 主仓库 **`main` 分支的 `docs/profile-spec.md`**（`schema_version = 1`）：

`https://github.com/Forgo7ten/Dockit/blob/main/docs/profile-spec.md`

若本机已检出 Dockit `main` 分支，优先直接读取其中的 `docs/profile-spec.md`。

## 使用方法

克隆本模板分支并初始化为自己的独立 Git 仓库，按需添加或修改 `profiles/` 下的环境：

```bash
git clone --branch profile-template --single-branch https://github.com/Forgo7ten/Dockit.git /path/to/my-profiles
cd /path/to/my-profiles
rm -rf .git
git init -b main

# 可通过脚手架新建环境，免提交试跑并执行协议校验
dockit profile new ai/claude
dockit --profile-dir ./profiles/ai/claude shell --rebuild
dockit profile validate

# 提交后安装到 Dockit（默认自动跟踪源仓库当前默认分支）
git add -A && git commit -m "feat: initialize custom profiles"
dockit repo add /path/to/my-profiles --name personal
dockit profile list --repo personal

# 目录模式：进入当前项目目录默认实例，或为同一源码目录开启独立命名实例
cd /path/to/workspace
dockit -p ubuntu
dockit -n exp1 -p ubuntu

# 全局模式：脱离当前目录使用全局默认或全局命名实例（挂载专属托管工作区）
dockit -g -p ubuntu
dockit -gn exp1 -p ubuntu
dockit workspace --list
```

- 仅预览不安装可执行 `dockit repo add SOURCE --list`。
- 绑定当前项目目录可执行 `dockit init -p ubuntu`（保存在用户全局 `config.toml`），之后在项目目录或任意子目录下直接运行 `dockit` 即可进入环境，或运行 `dockit exec -- <命令>` 执行单条命令。
- 全局模式下可通过 `dockit workspace -g -p ubuntu --ensure` 获取（并按需创建）宿主机托管工作区路径以直接拷入或读取文件。
- 本地仓库安装的是已提交到 Git 的版本；修改源仓库并执行 `git commit` 后，运行 `dockit repo update personal` 同步更新（若执行过 `commit --amend` 或 `rebase` 可加 `--force` 对齐）。
- 普通 `dockit` 默认复用已有容器；修改了 `Dockerfile` 或 `compose.yaml` 需要重建容器时，执行 `dockit shell --rebuild`。

## 使用辅助 Skill 编写、检查与迁移 Profile

仓库内置 `.agents/skills/dockit-profile-authoring/SKILL.md`，可供支持 Skill 的编程 Agent 生成新环境、将现有启动脚本整理为标准 Profile、执行只读合规检查或修复问题：

- 生成或迁移时默认将 `${DOCKIT_PROJECT_DIR}` 通过宿主机 Bind Mount 映射到容器内 `/data/workspace`（默认非 root 用户为 `orz`，支持构建期传入 `DOCKIT_USER` 覆盖），统一兼容目录/全局与默认/命名四种实例模式。
- 工作区以外的数据持久化由具体 Profile 根据场景选择：可使用宿主机 Bind Mount（如 `${DOCKIT_HOST_HOME}/...` 或按实例隔离的 `${DOCKIT_PROFILE_DATA_DIR}`，容器内映射目标目录由 Profile 自行指定）或 Docker Named Volume（Compose 顶层 `volumes:`），并在对应 `README.md` 说明准备步骤。
- 请在自己的源仓库中修改并提交，不要直接修改 `dockit repo ls --path` 下的本地检出目录。
