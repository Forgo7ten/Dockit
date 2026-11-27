# Dockit 开发约束 (AGENTS.md)

## 1. 协议与外部工具行为核实

- 制定实现方案、调用外部命令（Git、Docker Compose v2、fzf）或处理 Profile 配置项时，必须对照 [`docs/profile-spec.md`](docs/profile-spec.md) 与外部工具实际行为核实；区分已实测环境与未验证平台，以实际命令参数与已实现接口为准。
- 仓库分支、提交状态与容器运行状态统一以 Git 和 Docker Compose 实时查询结果为准，不单独维护本地 Profile 缓存索引或运行容器状态文件。

## 2. 文档分工与维护规则

- **文档目录分工**：
  - [`README.md`](README.md)：项目功能介绍、安装方式、快速上手与命令速查表；
  - [`docs/guide.md`](docs/guide.md)：用户指南（工作流程、仓库与环境管理详情、Git/SSH/缓存挂载配置示例与自定义 Profile 说明）；
  - [`docs/PRD.md`](docs/PRD.md)：产品需求规格（功能范围、交互规则、安全边界与验收标准）；
  - [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)：架构与模块设计（目录结构、数据结构、函数接口、存储路径编码、外部进程调用与测试范围）；
  - [`docs/profile-spec.md`](docs/profile-spec.md)：唯一的 Profile 协议规范（定义 CLI 与独立 Profile 仓库之间的目录结构、`profile.toml` 字段、通用环境变量与挂载要求；`profile-template` 分支与编写 Skill 统一引用该文件）。
- **需求变更确认与文档先行**：修改 [`docs/PRD.md`](docs/PRD.md) 或调整 [`docs/profile-spec.md`](docs/profile-spec.md) 的协议要求前，须先经用户明确确认，严禁私自更改需求。新增功能或修改现有行为时，先同步更新对应的 `docs/` 文档，确认各文档描述一致后再修改 `src/` 与 `tests/`；严禁未经文档定义擅自增减 CLI 子命令、参数选项、环境变量或配置文件。
- **客观描述当前实现**：`docs/` 与 `README.md` 统一采用平实、客观的技术表述描述当前实现，不写历史演进对比语句，不使用夸张宣传词或空泛套话。
- **用户文档同步**：涉及命令、参数、安装方式、目录位置或运行限制变动时，同步更新 [`README.md`](README.md) 与 [`docs/guide.md`](docs/guide.md)。

## 3. 代码结构与安全底线

- **模块职责分离**：CLI 命令层（`src/dockit/commands/`）负责参数解析、交互提示与终端输出；核心业务模块（`paths`、`config`、`profiles`、`repositories`、`selector`、`environment`、`compose`）保持可独立测试。Python 代码中不得硬编码特定业务工具链（如 AOSP、Claude、ccache、SSH 等）的专属逻辑。
- **全局配置与原子保存**：项目绑定统一保存在全局配置 `config.toml`，仓库登记保存在全局数据目录 `repos.json`，均通过同目录临时文件 + `os.replace` 原子写入；只读命令不得创建目录或改写配置。
- **外部进程与仓库操作安全**：所有外部命令统一使用参数列表（`shell=False`）调用，禁止拼接 Shell 字符串；仓库的安装、预览、扫描、检查更新与卸载禁止自动执行仓库内的宿主机脚本；`repo update` 必须先校验目标提交协议合规，默认执行 `--ff-only` 快进合并（仅在显式传入 `--force` 且检出目录无未提交文件修改时允许重置对齐远端分支）；`repo remove` 只允许删除 `repos/` 目录内的合法检出目录，不得自动停止或删除容器、镜像、全局绑定及 `<data-dir>/workspaces/`、`<data-dir>/data/` 下的持久化数据。
- **路径与凭据边界**：代码与文档严禁硬编码本机个人绝对路径或本地文件协议链接，仓库内部文档链接统一使用相对路径；终端日志与报错信息必须隐去 URL 中的用户名密码或访问令牌。

## 4. 提交与交付检查

- Git 提交信息遵循中文 Conventional Commits 格式，只描述本次提交最终引入的变更。
- Markdown 文档包含 Mermaid 代码块时，须通过 Mermaid 语法渲染校验。
- 交付前须实际运行并通过 `uv run ruff check .`、`uv run pytest`、`uv build`（涉及安装脚本、Git 仓库操作或 Docker Compose 调用时补充实际运行检查），如实说明「已在当前环境实测」「仅过单测/静态检查」与「未在目标平台实测」的范围。
